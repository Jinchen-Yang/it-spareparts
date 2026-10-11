"""将已构建的代码包发布到独立 FC 函数；凭据只从私有环境文件读取。"""

import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit

import oss2
from alibabacloud_fc20230330 import models
from alibabacloud_fc20230330.client import Client
from alibabacloud_tea_openapi.models import Config


def read_env(path):
    values = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key] = value.strip().strip("\"'")
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials-env", required=True)
    parser.add_argument("--runtime-env", required=True)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--function", default="it-shop-next-images")
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.function.startswith("it-shop-next-"):
        parser.error("函数名必须以 it-shop-next- 开头")
    credentials, runtime = read_env(args.credentials_env), read_env(args.runtime_env)
    region, bucket_name = runtime["OSS_REGION"], runtime["OSS_BUCKET"]
    secret = runtime["CLOUD_IMAGES_SECRET"]
    if len(secret) < 32:
        parser.error("CLOUD_IMAGES_SECRET 长度不足")
    package = Path(args.package)
    if not 0 < package.stat().st_size < 500 * 1024 * 1024:
        parser.error("代码包必须小于 500 MiB")
    with package.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    object_key = f"deployments/cloud-images/{digest}.zip"
    plan = {
        "function": args.function,
        "region": region,
        "runtime": "custom.debian11",
        "package_sha256": digest,
        "package_bytes": package.stat().st_size,
        "code_object": object_key,
        "cpu": 2,
        "memory_mib": 2048,
        "timeout_seconds": 330,
        "instance_concurrency": 2,
        "reserved_concurrency": 2,
    }
    print(json.dumps(plan, ensure_ascii=False))
    if not args.apply:
        return
    key = credentials["ALIBABA_CLOUD_ACCESS_KEY_ID"]
    access_secret = credentials["ALIBABA_CLOUD_ACCESS_KEY_SECRET"]
    client = Client(
        Config(
            access_key_id=key,
            access_key_secret=access_secret,
            endpoint=f"{args.account_id}.{region}.fc.aliyuncs.com",
            connect_timeout=10000,
            read_timeout=120000,
        )
    )
    existing = (
        client.list_functions(
            models.ListFunctionsRequest(
                prefix=args.function,
                limit=100,
            )
        ).body.functions
        or []
    )
    if any(f.function_name == args.function for f in existing):
        raise SystemExit("目标函数已存在；保留原配置，显式审核后再更新")
    bucket = oss2.Bucket(
        oss2.Auth(key, access_secret), f"https://oss-{region}.aliyuncs.com", bucket_name
    )
    bucket.put_object_from_file(
        object_key,
        str(package),
        headers={
            "Content-Type": "application/zip",
            "x-oss-forbid-overwrite": "true",
            "x-oss-meta-sha256": digest,
        },
    )
    env = {
        key: runtime[key]
        for key in (
            "OSS_REGION",
            "OSS_BUCKET",
            "OSS_ACCESS_KEY_ID",
            "OSS_ACCESS_KEY_SECRET",
            "CLOUD_IMAGES_SECRET",
        )
    }
    env.update(
        {
            "APP_ENV": "production",
            "OSS_ENDPOINT": f"https://oss-{region}-internal.aliyuncs.com",
            "CLOUD_BUNDLE_TIMEOUT_SECONDS": "300",
            "CLOUD_BUNDLE_FONT_PATH": "/code/fonts/NotoSansCJK-Regular.ttc",
            "PYTHONPATH": "/code/python:/code",
            "PYTHONDONTWRITEBYTECODE": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
        }
    )
    result = client.create_function(
        models.CreateFunctionRequest(
            body=models.CreateFunctionInput(
                function_name=args.function,
                description=f"it-shop-next PN 图片处理；package sha256={digest}",
                runtime="custom.debian11",
                handler="bootstrap",
                code=models.InputCodeLocation(
                    oss_bucket_name=bucket_name, oss_object_name=object_key
                ),
                custom_runtime_config=models.CustomRuntimeConfig(
                    command=["/var/fc/lang/python3.12/bin/python3"],
                    args=[
                        "-S",
                        "-m",
                        "uvicorn",
                        "app.cloud_worker:app",
                        "--host",
                        "0.0.0.0",
                        "--port",
                        "9000",
                        "--no-access-log",
                        "--no-proxy-headers",
                    ],
                    port=9000,
                ),
                environment_variables=env,
                cpu=2,
                memory_size=2048,
                disk_size=512,
                timeout=330,
                instance_concurrency=2,
                internet_access=True,
            )
        )
    )
    # 先设置并发上限，再建立 HTTP 入口；不设置预留实例。
    client.put_concurrency_config(
        args.function,
        models.PutConcurrencyConfigRequest(
            body=models.PutConcurrencyInput(reserved_concurrency=2),
        ),
    )
    trigger = client.create_trigger(
        args.function,
        models.CreateTriggerRequest(
            body=models.CreateTriggerInput(
                trigger_name="images-http",
                trigger_type="http",
                description="仅接受应用 HMAC 签名的小 JSON；不接收图片二进制",
                trigger_config=json.dumps({"authType": "anonymous", "methods": ["POST"]}),
            ),
        ),
    ).body
    url = trigger.http_trigger.url_internet
    if urlsplit(url).scheme != "https":
        raise SystemExit("FC 未返回 HTTPS 地址，未更新业务配置")
    plan.update({"function_arn": result.body.function_arn, "url": url})
    Path(args.receipt).write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"created": args.function, "url": url}, ensure_ascii=False))


if __name__ == "__main__":
    main()
