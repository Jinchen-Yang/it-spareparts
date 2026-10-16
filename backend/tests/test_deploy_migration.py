"""迁移只使用合成 PN、图片和临时 PostgreSQL schema，禁止外网。"""

import hashlib
import importlib
import json
import sys
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from PIL import Image as PillowImage
from sqlalchemy import event, text

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from deploy.migrate_legacy.source import (  # noqa: E402
    MigrationError,
    Snapshot,
    SourceAccount,
    SourceImage,
    SourcePN,
    build_snapshot,
    read_image,
    read_snapshot,
    validate_files,
)
from deploy.migrate_legacy.storage import OSSMigrationStorage  # noqa: E402
from deploy.preflight import validate  # noqa: E402


@pytest.fixture
def picture(tmp_path):
    output = BytesIO()
    PillowImage.new("RGB", (32, 20), "green").save(output, format="JPEG")
    data = output.getvalue()
    (tmp_path / "image.jpg").write_bytes(data)
    row = SourceImage(
        str(uuid4()),
        "TEST-PN",
        "image.jpg",
        "原图.jpg",
        "image/jpeg",
        hashlib.sha256(data).hexdigest(),
        len(data),
        "local",
        "photo_main",
        0,
    )
    return tmp_path, row, data


def test_read_image_and_duplicate_counts(picture):
    root, row, data = picture
    actual, info = read_image(root, row, provider="local")
    assert actual == data
    assert (info.width, info.height) == (32, 20)
    snapshot = Snapshot(
        (SourcePN("TEST-PN", "TEST-PN"),),
        (row, replace(row, source_id=str(uuid4()))),
        (SourceAccount(str(uuid4()), "TEST-PN", "去敏合同", 5, ""),),
    )
    report = validate_files(snapshot, root, "local")
    assert report["source_images"] == 2
    assert report["unique_pn_images"] == 1
    assert report["opening_bad_quantity"] == 5
    assert report["opening_good_quantity"] == 0


@pytest.mark.parametrize("key", ["../image.jpg", "/image.jpg", "x/../image.jpg", "x\\image.jpg"])
def test_unsafe_old_paths_rejected(picture, key):
    root, row, _ = picture
    with pytest.raises(MigrationError, match="路径"):
        read_image(root, replace(row, object_key=key), provider="local")


def test_symlink_hash_size_provider_rejected(picture):
    root, row, _ = picture
    (root / "link.jpg").symlink_to(root / "image.jpg")
    for changed, provider in (
        (replace(row, object_key="link.jpg"), "local"),
        (replace(row, sha256="0" * 64), "local"),
        (replace(row, size=row.size + 1), "local"),
        (row, "s3"),
    ):
        with pytest.raises(MigrationError):
            read_image(root, changed, provider=provider)


def test_normalization_collision_unknown_grade_negative_balance_rejected():
    with pytest.raises(MigrationError, match="归一"):
        build_snapshot([{"pn_norm": "ab–c"}, {"pn_norm": "AB-C"}], [], [], [])
    for grade, quantity in (("good", 1), ("bad", -1)):
        with pytest.raises(MigrationError, match="负余额"):
            build_snapshot(
                [], [], [], [{"pn_norm": "TEST", "condition": grade, "quantity": quantity}]
            )


def test_pn_only_metadata_and_quantity_zero_are_retained():
    snapshot = build_snapshot(
        [],
        [{"pn_norm": "pn-1", "description": "共同描述"}],
        [],
        [
            {
                "account_id": uuid4(),
                "pn_norm": "pn-2",
                "head": "来源甲",
                "condition": "bad",
                "quantity": 0,
                "description": "零库存",
            }
        ],
    )
    assert [pn.pn_norm for pn in snapshot.pns] == ["PN-1", "PN-2"]
    assert snapshot.pns[0].description == "共同描述"
    assert snapshot.accounts[0].quantity == 0


@pytest.fixture
def old_database(postgres_database, picture):
    root, row, data = picture
    file_id = uuid4()
    with postgres_database.engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num='0009_part_accounts'"))
        for statement in (
            "CREATE TABLE catalog_part (pn_norm text, pn_display text, brand text, "
            "category_major text, category_minor text, description text)",
            "CREATE TABLE merch_part_media_meta (pn_norm text, description text)",
            "CREATE TABLE platform_stored_file (file_id uuid, object_key text, original_name text, "
            "mime_type text, sha256 text, size_bytes bigint, storage_provider text)",
            "CREATE TABLE merch_part_media (media_id uuid, pn_norm text, kind text, position int, "
            "file_id uuid, uploaded_at timestamptz, removed_at timestamptz)",
            "CREATE TABLE dossier_part_account (account_id uuid, head text, pn_norm text, "
            "condition text, description text, file_quantity int, manual_delta int)",
        ):
            connection.execute(text(statement))
        connection.execute(
            text("INSERT INTO catalog_part VALUES ('TEST-PN','TEST-PN','', '', '', '')")
        )
        connection.execute(
            text(
                "INSERT INTO platform_stored_file VALUES "
                "(:id,'image.jpg','原图.jpg','image/jpeg',:sha,:size,'local')"
            ),
            {"id": file_id, "sha": row.sha256, "size": len(data)},
        )
        connection.execute(
            text(
                "INSERT INTO merch_part_media VALUES "
                "(:id,'TEST-PN','photo_main',0,:file,now(),NULL)"
            ),
            {"id": row.source_id, "file": file_id},
        )
        connection.execute(
            text(
                "INSERT INTO merch_part_media VALUES "
                "(:id,'TEST-PN','photo_detail',1,:file,now(),now())"
            ),
            {"id": uuid4(), "file": file_id},
        )
        connection.execute(
            text(
                "INSERT INTO dossier_part_account VALUES (:id,'去敏合同','TEST-PN','bad','',4,-1)"
            ),
            {"id": uuid4()},
        )
    return postgres_database, root


def test_source_real_postgres_is_repeatable_read_readonly(old_database):
    database, _ = old_database
    observed = []

    def observe(connection, cursor, statement, parameters, context, many):
        observed.append(statement)
        if statement.startswith("SELECT pn_norm"):
            cursor.execute("SHOW transaction_read_only")
            assert cursor.fetchone()[0] == "on"
            cursor.execute("SHOW transaction_isolation")
            assert cursor.fetchone()[0] == "repeatable read"

    event.listen(database.engine, "before_cursor_execute", observe)
    try:
        snapshot = read_snapshot(database.engine)
    finally:
        event.remove(database.engine, "before_cursor_execute", observe)
    assert len(snapshot.images) == 1  # 软删除 PN 素材未迁入
    assert snapshot.accounts[0].quantity == 3
    assert all(sql.startswith(("SELECT", "SET")) for sql in observed)
    assert all("dossier_unit" not in sql for sql in observed)


def test_dry_run_never_constructs_oss_or_writes_target(old_database, monkeypatch, tmp_path):
    cli = importlib.import_module("deploy.migrate_legacy.__main__")
    database, files = old_database
    calls = []
    monkeypatch.setattr(cli, "urls_from_environment", lambda: ("old", "new"))
    monkeypatch.setattr(cli, "Settings", lambda **kwargs: object())
    monkeypatch.setattr(cli, "create_engine", lambda *args, **kwargs: database.engine)
    monkeypatch.setattr(cli, "Database", lambda settings: database)
    monkeypatch.setattr(cli, "require_target", lambda *args: None)
    monkeypatch.setattr(cli, "review_target", lambda *args: {})
    monkeypatch.setattr(cli, "apply_snapshot", lambda *args, **kwargs: calls.append("apply"))
    monkeypatch.setattr(cli, "OSSMigrationStorage", lambda *args: calls.append("oss"))
    report = tmp_path / "report.json"
    result = cli.main(
        [
            "--source-id",
            "fixture",
            "--actor-id",
            str(uuid4()),
            "--files-root",
            str(files),
            "--legacy-provider",
            "local",
            "--report",
            str(report),
        ]
    )
    assert result == 0
    assert calls == []
    assert json.loads(report.read_text())["opening_bad_quantity"] == 3
    assert report.stat().st_mode & 0o777 == 0o600


def test_apply_requires_reviewed_snapshot_before_any_connection(tmp_path):
    cli = importlib.import_module("deploy.migrate_legacy.__main__")
    with pytest.raises(SystemExit) as error:
        cli.main(
            [
                "--source-id",
                "fixture",
                "--actor-id",
                str(uuid4()),
                "--files-root",
                str(tmp_path),
                "--legacy-provider",
                "local",
                "--report",
                str(tmp_path / "report"),
                "--apply",
            ]
        )
    assert error.value.code == 2


def production_values():
    return {
        "APP_ENV": "production",
        "SHOP_RELEASE": "a" * 40,
        "SHOP_RUNTIME_ENV_FILE": "/root/IT-shop/private/next.env",
        "SHOP_PUBLIC_ORIGIN": "https://acceptance.example.invalid",
        "SHOP_FRONTEND_PORT": "28088",
        "POSTGRES_DB": "shop_next",
        "POSTGRES_USER": "shop_next",
        "POSTGRES_PASSWORD": "test-long-password",
        "CONTAINER_DATABASE_URL": "postgresql+psycopg://shop_next:test-long-password@db/shop_next",
        "OSS_REGION": "cn-hangzhou",
        "OSS_ENDPOINT": "https://oss-cn-hangzhou.aliyuncs.com",
        "OSS_BUCKET": "unit-test",
        "OSS_ACCESS_KEY_ID": "fake",
        "OSS_ACCESS_KEY_SECRET": "fake",
        "CLOUD_IMAGES_URL": "https://function.example.invalid",
        "CLOUD_IMAGES_SECRET": "x" * 32,
    }


def test_production_preflight_and_isolation():
    assert validate(production_values()) == []
    invalid = {
        **production_values(),
        "SHOP_PUBLIC_ORIGIN": "http://example.invalid",
        "SHOP_FRONTEND_PORT": "80",
        "POSTGRES_DB": "itshop_prod",
        "SHOP_RELEASE": "latest",
    }
    assert len(validate(invalid)) >= 4
    compose = yaml.safe_load((ROOT / "deploy/prod.compose.yml").read_text())
    assert compose["name"] == "it-shop-next"
    for name, service in compose["services"].items():
        assert service["container_name"] == f"it-shop-next-{name}"
        if name != "frontend":
            assert not service.get("ports")
            # 除前端反代协作表需要外，其余服务不得接入 NocoDB 网络。
            assert service.get("networks") == ["private"]
    # 外部网络只允许两个，且只有 frontend 接入：NocoDB 前端面（/nc 反代按容器名解析 nocodb）
    # 和入口 Caddy 网络（Caddy 按容器名转发）。其余网络不得外连，防止误接宿主机或其他网络。
    external_networks = {
        name for name, network in compose["networks"].items() if network.get("external")
    }
    assert external_networks == {"nocodb-frontend", "ingress"}
    assert compose["services"]["frontend"]["networks"] == ["private", "nocodb-frontend", "ingress"]
    # 入口网络名固定默认值，只能整体覆盖；写错默认值会让重建后的 frontend 脱离 Caddy（公网 502）。
    assert (
        compose["networks"]["ingress"]["name"] == "${SHOP_INGRESS_NETWORK:-it-spareparts-ingress}"
    )
    # 两栈网络名表达式必须一致，否则 frontend 解析不到 nocodb；单侧改名时该断言失败。
    nocodb_compose = yaml.safe_load((ROOT / "deploy/nocodb/compose.yml").read_text())
    assert (
        nocodb_compose["networks"]["frontend"]["name"]
        == compose["networks"]["nocodb-frontend"]["name"]
    )
    assert compose["services"]["migrate"]["profiles"] == ["migration"]
    assert "alembic" not in str(compose["services"]["backend"]["command"])
    assert "cloud" not in " ".join(compose["services"])
    nginx = (ROOT / "deploy/nginx.production.conf").read_text()
    assert "proxy_read_timeout 300s;" in nginx  # 多步云登记/识别不能被生产代理提前截断。


def test_prod_compose_frontend_networks_stay_minimal():
    compose = yaml.safe_load((ROOT / "deploy/prod.compose.yml").read_text())
    # ingress 上裸名 frontend 已被 it-spareparts 与旧 it-shop-prod 的 frontend 容器共享，
    # 服务级网络必须保持纯列表；写成带 aliases/ipv4_address 等配置的映射会额外改写
    # 外部网络内的解析，等于悄悄改入口行为。
    frontend_networks = compose["services"]["frontend"]["networks"]
    assert isinstance(frontend_networks, list)
    assert all(isinstance(item, str) for item in frontend_networks)
    # 外部网络定义只允许 external 与 name 两个键，不添加 label/driver 等额外配置。
    assert set(compose["networks"]["ingress"]) == {"external", "name"}
    assert set(compose["networks"]["nocodb-frontend"]) == {"external", "name"}


def test_rollback_networks_override_only_adds_the_two_external_networks():
    override = yaml.safe_load((ROOT / "deploy/rollback-networks.override.yml").read_text())
    compose = yaml.safe_load((ROOT / "deploy/prod.compose.yml").read_text())
    # 回退 override 只给 ae658b2 基线（frontend 只接 private）补两个外部网络，
    # 其余一律不写，避免回退时夹带与网络无关的变更。
    assert set(override) == {"services", "networks"}
    assert set(override["services"]) == {"frontend"}
    assert set(override["services"]["frontend"]) == {"networks"}
    assert override["services"]["frontend"]["networks"] == ["nocodb-frontend", "ingress"]
    external = {
        name: network for name, network in compose["networks"].items() if network.get("external")
    }
    # 网络名表达式必须与 prod.compose.yml 完全一致，单侧改名时该断言失败。
    assert override["networks"] == external


def test_production_doc_uses_network_scripts_and_keeps_hard_gates():
    text = (ROOT / "deploy/PRODUCTION.md").read_text()
    # 网络存在性检查、发布门禁第 5 项、回退重建与兜底重接收进 deploy/scripts/ 的脚本，
    # 文档只调用脚本；行为（推导护栏、先查后接、硬失败）由 test_deploy_network_scripts.py
    # 用假 docker 验证，这里只保留结构性断言。
    env_flag = "--env-file /root/IT-shop/private/next.env"
    assert f"bash deploy/scripts/check-external-networks.sh {env_flag}" in text
    assert (
        'bash deploy/scripts/rollback-networks.sh gate --release-sha "$RELEASE_SHA" \\\n'
        f"     {env_flag}" in text
    )
    assert f"bash deploy/scripts/rollback-networks.sh up {env_flag}" in text
    assert f"bash deploy/scripts/rollback-networks.sh reconnect {env_flag}" in text
    # 过渡期主机上没有发布目录脚本：兜底 reconnect 必须能以 tools 目录绝对路径执行。
    assert (
        'bash "/root/IT-shop/releases/tools-$TOOLS_SHA/deploy/scripts/'
        'rollback-networks.sh" reconnect \\\n'
        f"       {env_flag}" in text
    )
    for name in ("check-external-networks.sh", "rollback-networks.sh"):
        assert (ROOT / "deploy/scripts" / name).is_file()
    # 旧的内联写法不得回流：grep|cut 导出网络名（遇 export 写法/注释/引号/CRLF 取错值），
    # 以及交互式 SSH 里会直接断开会话的 || { …; exit 1; } 硬失败块。
    assert "cut -d= -f2-" not in text
    assert '，停止发布"; exit 1; }' not in text
    assert '停止兜底"; exit 1; }' not in text
    # 禁止 source 含密钥的 env 文件；解析说明集中一处并被各处引用。
    assert "source /root/IT-shop/private" not in text
    assert ". /root/IT-shop/private" not in text
    assert text.count("「外部网络名的解析」") >= 3
    # 门禁第 5 项保持硬门禁：RELEASE_SHA 必设（占位符原样执行会被 :? 拦下），无豁免措辞。
    assert ': "${RELEASE_SHA:?须设置本次发布提交短 SHA}"' in text
    assert "硬门禁，无过渡豁免" in text
    assert "本次发布不因本项失败停止" not in text


def test_production_doc_transition_fallback_has_tools_source_and_bash_c_equivalent():
    text = (ROOT / "deploy/PRODUCTION.md").read_text()
    # 一次性过渡：现行 85ae2a1 发布目录里没有 deploy/scripts/（#56 与本 PR 均合并于其后），
    # 过渡期兜底必须写明脚本来源——从合并后 main 提交导出 tools 目录，TOOLS_SHA 必设防占位符
    # 原样执行，且该准备只放置文件、不改任何容器或网络。
    assert ': "${TOOLS_SHA:?须设置本 PR 合并后 main 的提交短 SHA}"' in text
    assert (
        'git archive "${TOOLS_SHA:?}" deploy | tar -x -C '
        '"/root/IT-shop/releases/tools-${TOOLS_SHA:?}"' in text
    )
    assert "只放置文件" in text
    assert (
        'bash "/root/IT-shop/releases/tools-$TOOLS_SHA/deploy/scripts/rollback-networks.sh" up '
        "--env-file /root/IT-shop/private/next.env" in text
    )
    # 逐调用点钉住执行目录说明：count 聚合会被非调用处的同串出现凑数，防不住单点删除。
    assert "即本次 `SHOP_RELEASE` 指向提交的短 SHA" in text  # 0020 窗口前检查
    assert "**执行目录**与 0020 窗口前准备相同" in text  # 0021 窗口前检查
    assert "下方命令在本项核对的同一发布目录" in text  # 发布门禁第 5 项
    assert "执行目录只决定从哪里取脚本" in text  # 回退 up
    # 无脚本等价兜底：整段包在 bash -c '...' 里，失败只退出子 shell、不断开交互式 SSH 会话。
    # 片段内不得出现单引号（会截断外层定界符）、exit 之外可能断开会话的写法，
    # 以及任何删除／断开／创建网络或 compose down 类破坏性操作；不碰旧系统。
    # 载荷内无单引号，start 之后第一个 ' 即外层定界符；定界符必须独占一行
    # （该行除缩进外仅有 '），否则说明载荷里混入单引号被提前截断。
    start = text.index("bash -c 'set -euo pipefail") + len("bash -c '")
    end = text.index("'", start)
    assert text[end : text.index("\n", end)].strip() == "'"
    snippet = text[start:end].rstrip()
    assert snippet.startswith("set -euo pipefail")
    assert "config --format json" in snippet
    assert "docker network inspect" in snippet
    assert "docker network connect" in snippet
    assert "NetworkSettings.Networks" in snippet
    # 黑名单须覆盖等价别名与递归删除（rm -rf 不含 rm -f 子串、network remove 不含 network rm）。
    for forbidden in (
        "logout",
        "exec ",
        "ssh ",
        "network disconnect",
        "network rm",
        "network remove",
        "network prune",
        "network create",
        "compose down",
        "compose rm",
        "compose stop",
        "compose kill",
        "compose restart",
        "rm -f",
        "rm -r",
        "docker rm",
        "docker stop",
        "docker kill",
        "docker system",
        "it-shop-prod",
    ):
        assert forbidden not in snippet


def test_migration_oss_uses_v4_and_rejects_existing_mismatched_content(monkeypatch):
    from types import SimpleNamespace

    import oss2
    from pydantic import SecretStr

    recorded = {}

    class Bucket:
        def __init__(self, auth, endpoint, bucket, **kwargs):
            recorded.update(auth=auth, region=kwargs["region"])

        def put_object(self, key, data, headers):
            recorded["headers"] = headers

        def head_object(self, key):
            return SimpleNamespace(
                content_length=3,
                headers={"Content-Type": "image/png", "x-oss-meta-sha256": "wrong-content"},
            )

    monkeypatch.setattr(oss2, "Bucket", Bucket)
    storage = OSSMigrationStorage(
        SimpleNamespace(
            oss_region="cn-hangzhou",
            oss_bucket="unit-test",
            oss_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            oss_access_key_id=SecretStr("fake-id"),
            oss_access_key_secret=SecretStr("fake-secret"),
        )
    )
    with pytest.raises(MigrationError, match="拒绝覆盖"):
        storage.put_verified("img/fake/PN_1.png", b"abc", "image/png")
    assert isinstance(recorded["auth"], oss2.ProviderAuthV4)
    assert recorded["region"] == "cn-hangzhou"
    assert recorded["headers"]["x-oss-forbid-overwrite"] == "true"
    assert recorded["headers"]["x-oss-meta-sha256"] == hashlib.sha256(b"abc").hexdigest()


@pytest.mark.parametrize(
    "name,value",
    [
        ("CLOUD_IMAGES_TIMEOUT_SECONDS", "91"),
        ("CLOUD_BUNDLE_TIMEOUT_SECONDS", "29"),
        ("CLOUD_BUNDLE_TIMEOUT_SECONDS", "901"),
        ("BUNDLE_JOB_TIMEOUT_SECONDS", "59"),
        ("BUNDLE_JOB_TIMEOUT_SECONDS", "1.5"),
        ("VISION_MODEL_TIMEOUT_SECONDS", "46"),
        ("RESEARCH_TIMEOUT_SECONDS", "121"),
        ("RESEARCH_BUDGET_TOKENS", "0"),
        ("RESEARCH_BUDGET_TOKENS", "2147483648"),
        ("RESEARCH_BUDGET_TOKENS", "1.5"),
        ("RESEARCH_UNKNOWN_IMAGE_TOKENS", "16385"),
        ("RESEARCH_UNKNOWN_IMAGE_TOKENS", "2147483648"),
        ("AI_CONFIDENCE_THRESHOLD", "nan"),
        ("AI_CONFIDENCE_THRESHOLD", "inf"),
        ("AI_WORKER_CONCURRENCY", "0"),
        ("AI_WORKER_CONCURRENCY", "11"),
        ("AI_WORKER_CONCURRENCY", "1.5"),
    ],
)
def test_production_preflight_rejects_bad_runtime_budget(name, value):
    errors = validate({**production_values(), name: value})
    assert any(name in error for error in errors)


@pytest.mark.parametrize(
    "name,value",
    [
        ("SHOP_INGRESS_NETWORK", "it spareparts"),
        ("SHOP_INGRESS_NETWORK", "ingress/next"),
        ("NOCODB_FRONTEND_NETWORK", "-nocodb"),
        ("NOCODB_FRONTEND_NETWORK", ".nocodb"),
    ],
)
def test_production_preflight_rejects_invalid_external_network_names(name, value):
    assert any(name in error for error in validate({**production_values(), name: value}))


def test_production_preflight_accepts_external_network_names():
    values = {
        **production_values(),
        "SHOP_INGRESS_NETWORK": "it-spareparts-ingress",
        "NOCODB_FRONTEND_NETWORK": "it-shop-nocodb-frontend",
    }
    assert validate(values) == []


def test_production_zip_watermark_and_model_boundaries():
    config = {
        **production_values(),
        "CLOUD_BUNDLE_TIMEOUT_SECONDS": "300",
        "BUNDLE_JOB_TIMEOUT_SECONDS": "900",
        "WATERMARK_TEXT": "公司名称",
    }
    assert validate(config) == []
    assert (
        validate(
            {
                **config,
                "AI_WORKER_CONCURRENCY": "10",
                "SEARCH_MODEL_PROVIDER": "deepseek",
                "SEARCH_MODEL_NAME": "deepseek-flash",
                "SEARCH_MODEL_API_KEY": "offline-key",
                "SEARCH_MODEL_BASE_URL": "https://api.deepseek.com/anthropic",
            }
        )
        == []
    )
    assert any(
        "CLOUD_BUNDLE_FONT_PATH" in error
        for error in validate({**config, "CLOUD_BUNDLE_FONT_PATH": "/test/font.otf"})
    )
    assert any("四项" in error for error in validate({**config, "VISION_MODEL_PROVIDER": "glm"}))
    assert any(
        "原生" in error
        for error in validate(
            {
                **config,
                "SEARCH_MODEL_PROVIDER": "qwen",
                "SEARCH_MODEL_NAME": "qwen-model",
                "SEARCH_MODEL_API_KEY": "offline-key",
                "SEARCH_MODEL_BASE_URL": "https://example.invalid/compatible-mode/v1",
            }
        )
    )


def test_production_template_covers_application_settings():
    from dotenv import dotenv_values

    from app.config import Settings

    values = dotenv_values(ROOT / "deploy/prod.env.example", interpolate=False)
    # 数据库URL由compose environment注入；字体只属于独立云运行端。
    runtime_only = {"DATABASE_URL", "CLOUD_BUNDLE_FONT_PATH"}
    assert {name.upper() for name in Settings.model_fields} - runtime_only <= values.keys()
    assert "CLOUD_BUNDLE_FONT_PATH" not in values
    assert (
        "CLOUD_BUNDLE_FONT_PATH"
        not in yaml.safe_load((ROOT / "deploy/prod.compose.yml").read_text())["x-runtime"][
            "environment"
        ]
    )
