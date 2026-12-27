"""独立 AI worker：模型和云处理均在短事务之外；每个节点提交可追查记录。"""

import argparse
import asyncio
import logging
import signal
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from copy import deepcopy
from pathlib import Path
from threading import Event
from time import monotonic
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.agents.adapters import create_research
from app.agents.contracts import ResearchBudgetExceeded, ResearchError, ResearchStopped
from app.agents.graph import build_graph
from app.agents.jobs import (
    apply_fields,
    claim_research,
    defer_research,
    fail_research,
    owned_research,
    renew_research,
)
from app.agents.manual_requests import ManualExecution, execution_context, finalize_revoked
from app.config import get_settings
from app.db import Database
from app.models import AgentJob
from app.services.catalog import research_context
from app.services.cloud_service import CloudPaused, park_expired_jobs
from app.services.itsp_catalog import sync_catalog

logger = logging.getLogger(__name__)
NODE_ORDER = [
    "search",
    "discover_images",
    "classify",
    "reference",
    "summarize",
    "find_images",
    "score",
]
WORKER_LOCK_KEY = 0x495453484F504149
HEARTBEAT_SECONDS = 30


class WorkerOwnershipError(RuntimeError):
    """同一数据库只有一个研究任务池，避免进程数叠加模型并发。"""


@contextmanager
def research_worker_lock(database):
    with database.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        acquired = connection.scalar(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK_KEY}
        )
        if not acquired:
            raise WorkerOwnershipError("已有 AI research worker 运行，拒绝启动第二个任务池")
        try:
            owner_pid = connection.scalar(text("SELECT pg_backend_pid()"))
            # 旧进程锁连接中断后，已有模型调用可能仍在收尾；租约到期前不叠加新任务池。
            with database.sessions() as session:
                live_claim = session.scalar(
                    select(AgentJob.id)
                    .where(
                        AgentJob.kind == "research",
                        AgentJob.status == "running",
                        AgentJob.locked_until > func.now(),
                    )
                    .limit(1)
                )
            if live_claim is not None:
                raise WorkerOwnershipError("仍有未到期的研究任务，请等待旧进程收尾或租约到期")

            def verify_owner():
                try:
                    if (
                        connection.invalidated
                        or connection.scalar(text("SELECT pg_backend_pid()")) != owner_pid
                    ):
                        raise WorkerOwnershipError("AI worker 数据库锁已失效，停止领取任务")
                except SQLAlchemyError:
                    raise WorkerOwnershipError("AI worker 数据库锁连接中断，停止领取任务") from None

            yield verify_owner
        finally:
            if not connection.invalidated:
                with suppress(SQLAlchemyError):
                    connection.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": WORKER_LOCK_KEY}
                    )


async def _heartbeat(sessions, claim):
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)

        def renew():
            with sessions.begin() as session:
                return renew_research(session, claim)

        if not await asyncio.to_thread(renew):
            return


async def process_claim(sessions, claim, adapter, image_importer=None, *, settings=None):
    execution = ManualExecution(sessions, claim)
    with execution_context(execution):
        await _process_claim(sessions, claim, adapter, image_importer, settings=settings)


async def _process_claim(sessions, claim, adapter, image_importer=None, *, settings=None):
    heartbeat = asyncio.create_task(_heartbeat(sessions, claim))
    failed_node = "search"
    try:
        async with asyncio.timeout(600):
            from app.agents.manual_requests import check_outbound

            capabilities = check_outbound()
            if settings is not None:
                await asyncio.to_thread(sync_catalog, sessions, settings, pn_ids=[claim.pn_id])
            with sessions.begin() as session:
                owned = owned_research(session, claim)
                if owned is None:
                    return
                pn, _, run = owned
                context = research_context(pn)
                checkpoint = run.result.get("_checkpoint")
                if not checkpoint:
                    run.snapshot = {**run.snapshot, "catalog": context}
                state = {
                    "pn": pn.pn_display,
                    "threshold": run.threshold,
                    **(checkpoint.get("state", {}) if checkpoint else {}),
                }
                state["steps"] = list(run.steps)
                state["capabilities"] = capabilities
                next_node = checkpoint["next_node"] if checkpoint else "search"
                if hasattr(adapter, "with_context"):
                    adapter = adapter.with_context(context)

            async def updates():
                if next_node is not None:
                    async for update in build_graph(
                        adapter, image_importer, start_at=next_node
                    ).astream(state, stream_mode="updates"):
                        yield update

            async for update in updates():
                for node, value in update.items():
                    state.update(value)
                    with sessions.begin() as session:
                        owned = owned_research(session, claim)
                        if owned is None:
                            return
                        run = owned[2]
                        run.steps = state["steps"]
                        run.cost_tokens = state.get("tokens", 0)
                        node_index = NODE_ORDER.index(node)
                        run.result = {
                            **run.result,
                            "_checkpoint": {
                                "state": deepcopy(
                                    {key: value for key, value in state.items() if key != "steps"}
                                ),
                                "next_node": NODE_ORDER[node_index + 1]
                                if node_index + 1 < len(NODE_ORDER)
                                else None,
                            },
                        }
                        if "search" in state:
                            run.models = {
                                **run.models,
                                "search": {
                                    key: state["search"].get(key, "")
                                    for key in ("provider", "model")
                                },
                            }
                        if "analysis" in state:
                            run.models = {
                                **run.models,
                                "text": {
                                    key: state["analysis"].get(key, "")
                                    for key in ("provider", "model")
                                },
                            }
                    failed_node = NODE_ORDER[min(NODE_ORDER.index(node) + 1, len(NODE_ORDER) - 1)]
            image_results = [
                {
                    "status": "failed",
                    "stage": "validate_image",
                    "error": "模型图片候选结构无效，已排除；文字结果独立保留",
                    "validation": issue,
                }
                for issue in state.get("analysis", {}).get("image_validation_errors", [])
            ]
            # 资料补全独立提交，候选图片校验或后续图片服务失败不撤销合法文字。
            with sessions.begin() as session:
                if not apply_fields(
                    session,
                    claim,
                    {
                        "fields": state.get("fields", []),
                        "images": state.get("images", []),
                        "image_results": image_results,
                    },
                    complete=False,
                ):
                    return
            for item in state.get("images", []):
                failed_node = "import_image"
                try:
                    if image_importer is None:
                        raise ResearchError("云端抓图尚未配置，候选资料已保留")
                    image_results.append(await image_importer.import_image(claim, item))
                except (CloudPaused, ResearchBudgetExceeded, ResearchStopped):
                    raise
                except Exception as error:
                    message = (
                        str(error)
                        if isinstance(error, ResearchError)
                        else f"云端抓图未完成（{type(error).__name__}）"
                    )
                    image_results.append(
                        {"source_url": item["source_url"], "status": "failed", "error": message}
                    )
                    with sessions.begin() as session:
                        owned = owned_research(session, claim)
                        if owned is None:
                            return
                        run = owned[2]
                        run.steps = [
                            *run.steps,
                            {"node": "import_image", "input": item, "error": message},
                        ]
            result = {
                "fields": state.get("fields", []),
                "images": state.get("images", []),
                "image_results": image_results,
            }
            retry_images = any(item.get("status") == "failed" for item in image_results) or (
                not state.get("images")
                and any(item.get("error") for item in state.get("discovery", []))
            )
            with sessions.begin() as session:
                applied = apply_fields(session, claim, result, complete=not retry_images)
                if applied and retry_images:
                    fail_research(
                        session,
                        claim,
                        "图片候选校验、发现或抓取未完成；文字结果已保留，将按任务预算重试",
                    )
    except CloudPaused as error:
        with sessions.begin() as session:
            if not finalize_revoked(session, claim):
                defer_research(session, claim, error)
    except Exception as error:
        message = (
            str(error)
            if isinstance(error, ResearchError)
            else "补全任务超时"
            if isinstance(error, TimeoutError)
            else f"补全暂未完成（{type(error).__name__}）"
        )
        with sessions.begin() as session:
            if finalize_revoked(session, claim):
                return
            owned = owned_research(session, claim)
            if owned is not None:
                owned[2].steps = [*owned[2].steps, {"node": failed_node, "error": message}]
                fail_research(
                    session, claim, message, terminal=isinstance(error, ResearchBudgetExceeded)
                )
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat


def run_once(
    sessions, adapter, *, threshold=0.7, image_importer=None, pn_ids=None, settings=None
) -> bool:
    with sessions.begin() as session:
        claim = claim_research(session, threshold, pn_ids=pn_ids)
    if claim is None:
        return False
    execute_claim(sessions, claim, adapter, image_importer, settings=settings)
    return True


def execute_claim(sessions, claim, adapter, image_importer=None, *, settings=None):
    asyncio.run(process_claim(sessions, claim, adapter, image_importer, settings=settings))


def run_worker(
    database,
    adapter,
    settings,
    *,
    image_importer=None,
    stopping=None,
    pn_ids=None,
    maximum=None,
    once=False,
    pause_file=None,
):
    """最多保留 N 个已领取任务，无预取队列；尝试数在领取时计入预算。"""
    stopping = stopping if stopping is not None else Event()
    concurrency = 1 if once else settings.ai_worker_concurrency
    maximum = 1 if once else maximum
    if maximum is not None and maximum < 1:
        raise ValueError("maximum 必须大于 0")
    attempted, last_sync = 0, 0.0
    futures = set()
    with research_worker_lock(database) as verify_owner:
        with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="research") as pool:
            logger.info("AI 补全 worker 已启动（单进程，最多 %s 个并发任务）", concurrency)
            try:
                while not stopping.is_set():
                    finished = {future for future in futures if future.done()}
                    futures.difference_update(finished)
                    for future in finished:
                        try:
                            future.result()
                        except Exception:
                            logger.warning("AI 任务处理异常，未完成任务按租约与重试预算恢复")
                    verify_owner()
                    if settings.ai_paused or (pause_file and pause_file.exists()):
                        if maximum is not None:
                            break
                        stopping.wait(1)
                        continue
                    if maximum is not None and attempted >= maximum:
                        break
                    if len(futures) >= concurrency:
                        wait(futures, timeout=0.5, return_when=FIRST_COMPLETED)
                        continue
                    try:
                        if monotonic() - last_sync > 60:
                            sync_catalog(database.sessions, settings, pn_ids=pn_ids)
                            last_sync = monotonic()
                        # 同步期间可能收到暂停信号，不再领取下一个任务。
                        if stopping.is_set() or (pause_file and pause_file.exists()):
                            continue
                        # 上游同步可能长时间阻塞；领取前再次确认进程锁仍属于本连接。
                        verify_owner()
                        with database.sessions.begin() as session:
                            claim = claim_research(
                                session, settings.ai_confidence_threshold, pn_ids=pn_ids
                            )
                    except CloudPaused:
                        park_expired_jobs(database.sessions)
                        if maximum is not None and not futures:
                            break
                        stopping.wait(1)
                        continue
                    except SQLAlchemyError:
                        logger.warning("AI 队列暂不可用，稍后重试")
                        stopping.wait(1)
                        continue
                    if claim is None:
                        if maximum is not None and not futures:
                            break
                        stopping.wait(0.5)
                        continue
                    attempted += 1
                    futures.add(
                        pool.submit(
                            execute_claim,
                            database.sessions,
                            claim,
                            adapter,
                            image_importer,
                            settings=settings,
                        )
                    )
            finally:
                # 暂停/退出只停止领取；在途任务保持续租和分阶段提交，完成后才释放进程锁。
                for future in futures:
                    try:
                        future.result()
                    except Exception:
                        logger.warning("AI 任务处理异常，未完成任务按租约与重试预算恢复")
                drain = getattr(image_importer, "drain", None)
                if drain is not None:
                    drain()
    return attempted


def main():
    from app.agents.images import CloudResearchImages, HTTPWatermarkInspector
    from app.services.cloud_images import create_cloud_images
    from app.services.storage import create_storage

    parser = argparse.ArgumentParser(description="单进程有界并发执行 AI 商品补全")
    parser.add_argument("--pn-id", type=UUID, action="append", help="仅处理指定 PN，可重复")
    parser.add_argument("--max-jobs", type=int, help="本次最多执行的任务尝试数")
    parser.add_argument("--once", action="store_true", help="最多执行一次，然后退出")
    parser.add_argument(
        "--pause-file", type=Path, help="文件存在时停止领取新任务；当前任务正常收尾"
    )
    args = parser.parse_args()
    if args.max_jobs is not None and args.max_jobs < 1:
        parser.error("--max-jobs 必须大于 0")
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    database = Database(settings)
    storage = create_storage(settings)
    cloud = create_cloud_images(settings, sessions=database.sessions)
    importer = CloudResearchImages(
        database.sessions, cloud, storage, HTTPWatermarkInspector(settings)
    )
    adapter = create_research(settings)
    try:
        run_worker(
            database,
            adapter,
            settings,
            image_importer=importer,
            stopping=stopping,
            pn_ids=args.pn_id,
            maximum=args.max_jobs,
            once=args.once,
            pause_file=args.pause_file,
        )
    except WorkerOwnershipError as error:
        logger.error("%s", error)
        raise SystemExit(1) from None
    finally:
        importer.close()
        database.dispose()


if __name__ == "__main__":
    main()
