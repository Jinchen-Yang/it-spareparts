"""部署网络脚本测试：PATH 里放假 docker 可执行文件离线验证行为，不触碰真实 Docker。

覆盖 #57 评审要求的结构性场景：标签为空／指向回退目录／两标签不一致／override 不存在时
非零退出且不调用 up 或 network connect；正常时先 inspect 后 connect、已接入不重复 connect；
网络不存在时非零退出。
"""

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
CHECK_SCRIPT = ROOT / "deploy/scripts/check-external-networks.sh"
ROLLBACK_SCRIPT = ROOT / "deploy/scripts/rollback-networks.sh"
DEFAULT_INGRESS = "it-spareparts-ingress"
DEFAULT_NOCODB = "it-shop-nocodb-frontend"
BACKEND = "it-shop-next-backend"
FRONTEND = "it-shop-next-frontend"

FAKE_DOCKER = r'''#!/usr/bin/env python3
"""假 docker：按 FAKE_DOCKER_STATE 指向的 JSON 状态应答，全部调用追加到 calls.jsonl。"""
import json
import os
import sys

state_path = os.environ["FAKE_DOCKER_STATE"]
with open(state_path) as handle:
    state = json.load(handle)
argv = sys.argv[1:]
with open(state["calls_path"], "a") as log:
    log.write(json.dumps({"argv": argv, "shop_release": os.environ.get("SHOP_RELEASE")}) + "\n")

if argv[0] == "compose" and "config" in argv:
    if state.get("config_error"):
        sys.stderr.write(state["config_error"] + "\n")
        sys.exit(1)
    json.dump(
        {
            "networks": {
                "ingress": {"name": state["ingress"]},
                "nocodb-frontend": {"name": state["nocodb"]},
                "private": {"name": "it-shop-next_private"},
            }
        },
        sys.stdout,
    )
    sys.exit(0)

if argv[0] == "compose" and "up" in argv:
    if state.get("up_error"):
        sys.stderr.write(state["up_error"] + "\n")
        sys.exit(1)
    sys.exit(0)

if argv[0] == "network" and argv[1] == "inspect":
    members = state["networks"].get(argv[2])
    if members is None:
        sys.exit(1)
    if "--format" in argv:
        if argv[2] in state.get("readback_fail_networks", []):
            sys.stderr.write("network disappeared between checks\n")
            sys.exit(1)
        sys.stdout.write(" ".join(members) + " \n")
    sys.exit(0)

if argv[0] == "network" and argv[1] == "connect":
    state["frontend_networks"].append(argv[2])
    with open(state_path, "w") as handle:
        json.dump(state, handle)
    sys.exit(0)

if argv[0] == "inspect":
    container = argv[1]
    if container not in state["labels"] and container != "it-shop-next-frontend":
        sys.stderr.write("no such container\n")
        sys.exit(1)
    template = argv[argv.index("--format") + 1]
    if "working_dir" in template:
        sys.stdout.write(state["labels"].get(container, "") + "\n")
    elif "NetworkSettings.Networks" in template:
        sys.stdout.write(" ".join(state["frontend_networks"]) + " \n")
    sys.exit(0)

sys.stderr.write("unexpected argv: %r\n" % argv)
sys.exit(9)
'''


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    state_path = tmp_path / "state.json"
    calls_path = tmp_path / "calls.jsonl"
    env_file = tmp_path / "next.env"
    env_file.write_text("SHOP_RELEASE=old-release\n")
    compose_file = tmp_path / "prod.compose.yml"
    compose_file.write_text("services: {}\nnetworks: {}\n")
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(state_path))

    def configure(**overrides):
        state = {
            "ingress": DEFAULT_INGRESS,
            "nocodb": DEFAULT_NOCODB,
            "networks": {
                DEFAULT_INGRESS: ["it-spareparts-caddy-1"],
                DEFAULT_NOCODB: ["it-shop-nocodb-nocodb-1"],
            },
            "labels": {},
            "frontend_networks": [],
            "calls_path": str(calls_path),
        }
        state.update(overrides)
        state_path.write_text(json.dumps(state))

    def run(script, *args):
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}:{env['PATH']}"
        return subprocess.run(
            ["bash", str(script), *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
        )

    def calls():
        if not calls_path.exists():
            return []
        return [json.loads(line) for line in calls_path.read_text().splitlines()]

    def connect_calls():
        return [call for call in calls() if call["argv"][:2] == ["network", "connect"]]

    def up_calls():
        return [c for c in calls() if c["argv"][:1] == ["compose"] and "up" in c["argv"]]

    def prepare_release_dir():
        # 推导目录不能落在 /root/IT-shop/releases/next-rb-* 下，用临时目录模拟发布目录。
        deploy_dir = tmp_path / "releases" / "next-abc1234" / "deploy"
        deploy_dir.mkdir(parents=True)
        (deploy_dir / "rollback-networks.override.yml").write_text("services: {}\nnetworks: {}\n")
        rb_deploy_dir = tmp_path / "releases" / "next-rb-dd9625f" / "deploy"
        rb_deploy_dir.mkdir(parents=True)
        rb_compose = rb_deploy_dir / "prod.compose.yml"
        rb_compose.write_text("services: {}\nnetworks: {}\n")
        return deploy_dir, rb_compose

    def run_check():
        return run(CHECK_SCRIPT, "--env-file", str(env_file), "--compose", str(compose_file))

    def run_up(rb_compose):
        return run(
            ROLLBACK_SCRIPT,
            "up",
            "--env-file",
            str(env_file),
            "--rollback-compose",
            str(rb_compose),
        )

    def run_gate(sha, releases_root, rb_compose):
        return run(
            ROLLBACK_SCRIPT,
            "gate",
            "--release-sha",
            sha,
            "--releases-root",
            str(releases_root),
            "--rollback-compose",
            str(rb_compose),
            "--env-file",
            str(env_file),
        )

    def run_reconnect():
        return run(
            ROLLBACK_SCRIPT,
            "reconnect",
            "--env-file",
            str(env_file),
            "--compose",
            str(compose_file),
        )

    return SimpleNamespace(
        configure=configure,
        run=run,
        calls=calls,
        connect_calls=connect_calls,
        up_calls=up_calls,
        prepare_release_dir=prepare_release_dir,
        run_check=run_check,
        run_up=run_up,
        run_gate=run_gate,
        run_reconnect=run_reconnect,
        env_file=env_file,
        compose_file=compose_file,
        bin_dir=bin_dir,
        tmp_path=tmp_path,
    )


def find_call_position(calls, predicate):
    return next(i for i, call in enumerate(calls) if predicate(call["argv"]))


def is_container_inspect(argv, container, marker):
    return argv[:1] == ["inspect"] and argv[1] == container and marker in " ".join(argv)


@pytest.mark.parametrize(
    "script",
    [CHECK_SCRIPT, ROLLBACK_SCRIPT],
    ids=["check-external-networks", "rollback-networks"],
)
def test_scripts_are_safe_by_construction(script):
    text = script.read_text()
    # 严格模式；不得出现任何删除、断开、网络创建或 compose down 类破坏性操作；不碰旧系统。
    assert "set -euo pipefail" in text
    for forbidden in (
        "network disconnect",
        "network rm",
        "network prune",
        "network create",
        "compose down",
        "rm -f",
        "it-shop-prod",
    ):
        assert forbidden not in text


def test_check_prints_names_members_and_fails_when_network_missing(fake_docker):
    fake_docker.configure(networks={DEFAULT_NOCODB: ["it-shop-nocodb-nocodb-1"]})
    result = fake_docker.run_check()
    assert result.returncode != 0
    assert f"缺少外部网络 {DEFAULT_INGRESS}" in result.stderr
    assert fake_docker.connect_calls() == []
    assert fake_docker.up_calls() == []


def test_check_passes_and_reads_back_members(fake_docker):
    fake_docker.configure()
    result = fake_docker.run_check()
    assert result.returncode == 0, result.stderr
    assert f"ingress={DEFAULT_INGRESS}" in result.stdout
    assert f"nocodb-frontend={DEFAULT_NOCODB}" in result.stdout
    assert "it-spareparts-caddy-1" in result.stdout
    assert "it-shop-nocodb-nocodb-1" in result.stdout
    assert fake_docker.connect_calls() == []


def test_check_fails_clearly_when_env_file_missing(fake_docker):
    fake_docker.configure()
    result = fake_docker.run(CHECK_SCRIPT, "--env-file", str(fake_docker.tmp_path / "absent.env"))
    assert result.returncode != 0
    assert "环境文件不存在" in result.stderr
    assert fake_docker.calls() == []


def test_check_fails_when_member_readback_fails(fake_docker):
    # 存在性检查通过但成员回读失败（网络在两次 inspect 之间被删除）也必须硬失败，不得以 0 退出。
    fake_docker.configure(readback_fail_networks=[DEFAULT_NOCODB])
    result = fake_docker.run_check()
    assert result.returncode != 0
    assert f"读取网络 {DEFAULT_NOCODB} 成员失败" in result.stderr
    assert fake_docker.connect_calls() == []
    assert fake_docker.up_calls() == []


def test_override_path_derives_from_labels(fake_docker):
    deploy_dir, _ = fake_docker.prepare_release_dir()
    fake_docker.configure(labels={BACKEND: str(deploy_dir), FRONTEND: str(deploy_dir)})
    result = fake_docker.run(ROLLBACK_SCRIPT, "override-path")
    assert result.returncode == 0, result.stderr
    assert f"CURRENT_DEPLOY_DIR={deploy_dir}" in result.stdout
    assert f"NETWORKS_OVERRIDE={deploy_dir}/rollback-networks.override.yml" in result.stdout
    assert fake_docker.up_calls() == []
    assert fake_docker.connect_calls() == []


@pytest.mark.parametrize(
    ("labels", "message"),
    [
        ({}, "无法读取"),
        ({BACKEND: "", FRONTEND: ""}, "标签为空"),
        ({BACKEND: "/root/IT-shop/releases/next-rb-dd9625f/deploy", FRONTEND: "x"}, "回退目录"),
        (
            {
                BACKEND: "/root/IT-shop/releases/next-aaa1111/deploy",
                FRONTEND: "/root/IT-shop/releases/next-bbb2222/deploy",
            },
            "不一致",
        ),
    ],
    ids=["backend-missing", "empty-label", "rollback-dir", "label-mismatch"],
)
def test_override_path_fails_on_bad_labels_without_side_effects(fake_docker, labels, message):
    fake_docker.prepare_release_dir()
    fake_docker.configure(labels=labels)
    result = fake_docker.run(ROLLBACK_SCRIPT, "override-path")
    assert result.returncode != 0
    assert message in result.stderr
    # 推导失败不得触碰 compose（config/up）与 network connect。
    assert all(call["argv"][0] != "compose" for call in fake_docker.calls())
    assert fake_docker.connect_calls() == []


def test_override_path_fails_when_override_missing(fake_docker):
    deploy_dir, _ = fake_docker.prepare_release_dir()
    (deploy_dir / "rollback-networks.override.yml").unlink()
    fake_docker.configure(labels={BACKEND: str(deploy_dir), FRONTEND: str(deploy_dir)})
    result = fake_docker.run(ROLLBACK_SCRIPT, "override-path")
    assert result.returncode != 0
    assert "缺少回退网络 override" in result.stderr
    assert all(call["argv"][0] != "compose" for call in fake_docker.calls())
    assert fake_docker.connect_calls() == []


def test_up_prechecks_before_stacked_up_and_reads_back_networks(fake_docker):
    deploy_dir, rb_compose = fake_docker.prepare_release_dir()
    fake_docker.configure(
        labels={BACKEND: str(deploy_dir), FRONTEND: str(deploy_dir)},
        frontend_networks=["it-shop-next_private", DEFAULT_NOCODB, DEFAULT_INGRESS],
    )
    result = fake_docker.run_up(rb_compose)
    assert result.returncode == 0, result.stderr
    calls = fake_docker.calls()
    up_calls = fake_docker.up_calls()
    assert len(up_calls) == 1
    up_argv = up_calls[0]["argv"]
    # 叠加顺序：回退 compose 在前、推导出的 override 在后；服务与项目名与文档一致。
    assert up_argv[:6] == [
        "compose",
        "--env-file",
        str(fake_docker.env_file),
        "-f",
        str(rb_compose),
        "-f",
    ]
    assert up_argv[6] == f"{deploy_dir}/rollback-networks.override.yml"
    assert up_argv[7:13] == ["-p", "it-shop-next", "up", "-d", "--no-deps", "backend"]
    assert up_argv[13:] == ["worker", "frontend"]
    # SHOP_RELEASE=rb-dd9625f 只对该条命令生效（以环境前缀传入）。
    assert up_calls[0]["shop_release"] == "rb-dd9625f"
    # 两条网络名解析（config）都必须叠加回退 compose 与推导出的 override：回退分支 compose 只
    # 定义 private，ingress／nocodb-frontend 两个键仅由 override 提供，漏叠任一文件解析必失败。
    config_calls = [c for c in calls if c["argv"][:1] == ["compose"] and "config" in c["argv"]]
    assert len(config_calls) == 2
    for config_argv in (c["argv"] for c in config_calls):
        assert config_argv[config_argv.index("-f") + 1] == str(rb_compose)
        second_file = config_argv.index("-f", config_argv.index("-f") + 1) + 1
        assert config_argv[second_file] == f"{deploy_dir}/rollback-networks.override.yml"
    # 顺序：先读两个容器标签，再解析网络名（config），再 up，最后回读 frontend 网络。
    positions = {
        "up": calls.index(up_calls[0]),
        "labels_backend": find_call_position(
            calls, lambda a: is_container_inspect(a, BACKEND, "working_dir")
        ),
        "labels_frontend": find_call_position(
            calls, lambda a: is_container_inspect(a, FRONTEND, "working_dir")
        ),
        "config": find_call_position(calls, lambda a: a[:1] == ["compose"] and "config" in a),
        "readback": find_call_position(
            calls, lambda a: is_container_inspect(a, FRONTEND, "NetworkSettings")
        ),
    }
    assert (
        positions["labels_backend"]
        < positions["labels_frontend"]
        < positions["config"]
        < positions["up"]
    )
    assert positions["readback"] > positions["up"]
    # SHOP_RELEASE 只注入 up 那一条命令，其余调用不得带出该值（防回归到 export 写法）。
    assert all(call["shop_release"] is None for i, call in enumerate(calls) if i != positions["up"])
    assert "frontend 网络：" in result.stdout
    assert "回读通过" in result.stdout


def test_up_aborts_on_precheck_failure_without_running_up(fake_docker):
    deploy_dir, rb_compose = fake_docker.prepare_release_dir()
    (deploy_dir / "rollback-networks.override.yml").unlink()
    fake_docker.configure(labels={BACKEND: str(deploy_dir), FRONTEND: str(deploy_dir)})
    result = fake_docker.run_up(rb_compose)
    assert result.returncode != 0
    assert "缺少回退网络 override" in result.stderr
    assert fake_docker.up_calls() == []
    assert fake_docker.connect_calls() == []


def test_up_fails_readback_when_frontend_network_missing(fake_docker):
    deploy_dir, rb_compose = fake_docker.prepare_release_dir()
    fake_docker.configure(
        labels={BACKEND: str(deploy_dir), FRONTEND: str(deploy_dir)},
        frontend_networks=["it-shop-next_private", DEFAULT_NOCODB],
    )
    result = fake_docker.run_up(rb_compose)
    assert result.returncode != 0
    assert f"缺少网络 {DEFAULT_INGRESS}" in result.stderr


def test_gate_validates_release_dir_and_stacked_config(fake_docker):
    deploy_dir, rb_compose = fake_docker.prepare_release_dir()
    releases_root = deploy_dir.parent.parent
    fake_docker.configure()
    result = fake_docker.run_gate("abc1234", releases_root, rb_compose)
    assert result.returncode == 0, result.stderr
    assert f"NEW_DEPLOY_DIR={deploy_dir}" in result.stdout
    assert f"NETWORKS_OVERRIDE={deploy_dir}/rollback-networks.override.yml" in result.stdout
    config_calls = [
        c for c in fake_docker.calls() if c["argv"][:1] == ["compose"] and "config" in c["argv"]
    ]
    assert len(config_calls) == 1
    argv = config_calls[0]["argv"]
    assert argv[argv.index("-f") + 1] == str(rb_compose)
    second_file = argv.index("-f", argv.index("-f") + 1) + 1
    assert argv[second_file] == f"{deploy_dir}/rollback-networks.override.yml"
    assert "--quiet" in argv
    assert fake_docker.up_calls() == []


@pytest.mark.parametrize(
    ("sha", "message"),
    [
        ("rb-dd9625f", "回退制品"),
        ("unknown9999", "发布目录不存在"),
        ("nooverride", "缺少回退网络 override"),
    ],
    ids=["rb-sha", "missing-dir", "missing-override"],
)
def test_gate_fails_with_clear_errors(fake_docker, sha, message):
    deploy_dir, rb_compose = fake_docker.prepare_release_dir()
    # nooverride：发布目录存在但没有 override 文件。
    empty_dir = deploy_dir.parent.parent / "next-nooverride" / "deploy"
    empty_dir.mkdir(parents=True)
    releases_root = deploy_dir.parent.parent
    fake_docker.configure()
    result = fake_docker.run_gate(sha, releases_root, rb_compose)
    assert result.returncode != 0
    assert message in result.stderr
    assert fake_docker.up_calls() == []


def test_gate_requires_release_sha(fake_docker):
    fake_docker.configure()
    result = fake_docker.run(ROLLBACK_SCRIPT, "gate", "--env-file", str(fake_docker.env_file))
    assert result.returncode != 0
    assert "--release-sha" in result.stderr


def test_reconnect_connects_only_missing_networks_after_inspect(fake_docker):
    fake_docker.configure(frontend_networks=["it-shop-next_private", DEFAULT_INGRESS])
    result = fake_docker.run_reconnect()
    assert result.returncode == 0, result.stderr
    connects = fake_docker.connect_calls()
    # 已接入 ingress 不重复连接，只补 nocodb-frontend，且先 inspect 后 connect。
    assert [c["argv"] for c in connects] == [["network", "connect", DEFAULT_NOCODB, FRONTEND]]
    calls = fake_docker.calls()
    attached_inspect = find_call_position(
        calls, lambda a: is_container_inspect(a, FRONTEND, "NetworkSettings")
    )
    assert attached_inspect < calls.index(connects[0])
    assert f"已接入 {DEFAULT_INGRESS}" in result.stdout
    assert f"已重接 {DEFAULT_NOCODB}" in result.stdout


def test_reconnect_skips_when_already_attached(fake_docker):
    fake_docker.configure(
        frontend_networks=["it-shop-next_private", DEFAULT_NOCODB, DEFAULT_INGRESS]
    )
    result = fake_docker.run_reconnect()
    assert result.returncode == 0, result.stderr
    assert fake_docker.connect_calls() == []
    assert f"已接入 {DEFAULT_INGRESS}" in result.stdout
    assert f"已接入 {DEFAULT_NOCODB}" in result.stdout


def test_reconnect_hard_fails_when_network_missing(fake_docker):
    fake_docker.configure(
        networks={DEFAULT_NOCODB: ["it-shop-nocodb-nocodb-1"]},
        frontend_networks=["it-shop-next_private"],
    )
    result = fake_docker.run_reconnect()
    assert result.returncode != 0
    assert f"缺少外部网络 {DEFAULT_INGRESS}" in result.stderr
    assert fake_docker.connect_calls() == []


def test_rollback_script_rejects_unknown_subcommand(fake_docker):
    fake_docker.configure()
    result = fake_docker.run(ROLLBACK_SCRIPT, "teardown")
    assert result.returncode != 0
    assert fake_docker.calls() == []


# PRODUCTION.md 一次性过渡的无脚本等价兜底：抽出 bash -c '...' 的载荷，用假 docker 离线执行。
BASH_C_PLACEHOLDER = "tools_sha=<本 PR 合并后 main 的提交短SHA>"


def extract_bash_c_payload():
    text = (ROOT / "deploy/PRODUCTION.md").read_text()
    start = text.index("bash -c 'set -euo pipefail") + len("bash -c '")
    # 载荷内无单引号，start 之后第一个 ' 即外层定界符；定界符必须独占一行
    # （该行除缩进外仅有 '），否则说明载荷里混入单引号被提前截断。
    end = text.index("'", start)
    assert text[end : text.index("\n", end)].strip() == "'"
    return text[start:end].rstrip()


def run_bash_c_fallback(fake_docker, tools_root, sha, prepare=True):
    payload = extract_bash_c_payload()
    assert BASH_C_PLACEHOLDER in payload
    payload = payload.replace(BASH_C_PLACEHOLDER, f"tools_sha={sha}")
    if prepare:
        deploy_dir = tools_root / f"tools-{sha}" / "deploy"
        deploy_dir.mkdir(parents=True)
        (deploy_dir / "prod.compose.yml").write_text("services: {}\nnetworks: {}\n")
    env = dict(os.environ)
    env["PATH"] = f"{fake_docker.bin_dir}:{env['PATH']}"
    env["TOOLS_ROOT"] = str(tools_root)
    return subprocess.run(
        ["bash", "-c", payload],
        capture_output=True,
        text=True,
        env=env,
        cwd=fake_docker.tmp_path,
    )


def test_bash_c_equivalent_fallback_connects_only_missing_networks(fake_docker, tmp_path):
    fake_docker.configure(frontend_networks=["it-shop-next_private", DEFAULT_INGRESS])
    result = run_bash_c_fallback(fake_docker, tmp_path / "releases", "tools9999")
    assert result.returncode == 0, result.stderr
    # 已接入 ingress 不重复连接，只补 nocodb-frontend；与 reconnect 脚本同法。
    assert [c["argv"] for c in fake_docker.connect_calls()] == [
        ["network", "connect", DEFAULT_NOCODB, FRONTEND]
    ]
    assert f"ingress={DEFAULT_INGRESS}" in result.stdout
    assert f"已接入 {DEFAULT_INGRESS}" in result.stdout
    assert f"已重接 {DEFAULT_NOCODB}" in result.stdout
    assert "网络回读通过" in result.stdout


def test_bash_c_equivalent_fallback_hard_fails_when_network_missing(fake_docker, tmp_path):
    fake_docker.configure(networks={DEFAULT_NOCODB: ["it-shop-nocodb-nocodb-1"]})
    result = run_bash_c_fallback(fake_docker, tmp_path / "releases", "tools9999")
    assert result.returncode != 0
    assert f"缺少外部网络 {DEFAULT_INGRESS}" in result.stderr
    assert fake_docker.connect_calls() == []


def test_bash_c_equivalent_fallback_fails_when_tools_dir_missing(fake_docker, tmp_path):
    fake_docker.configure()
    result = run_bash_c_fallback(fake_docker, tmp_path / "releases", "tools9999", prepare=False)
    assert result.returncode != 0
    assert "先按上文一次性过渡放置 tools 目录" in result.stderr
    assert fake_docker.calls() == []
