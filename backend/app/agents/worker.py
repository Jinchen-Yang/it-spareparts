"""独立 AI worker：模型和云处理均在短事务之外；每个节点提交可追查记录。"""

import asyncio
import logging
import signal
from contextlib import suppress
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

from app.agents.adapters import create_research
from app.agents.contracts import ResearchError
from app.agents.graph import build_graph
from app.agents.jobs import (
    apply_fields,
    claim_research,
    fail_research,
    owned_research,
    renew_research,
)
from app.config import get_settings
from app.db import Database
from app.models import PN, AgentRun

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


async def _heartbeat(sessions, claim):
    while True:
        await asyncio.sleep(30)

        def renew():
            with sessions.begin() as session:
                return renew_research(session, claim)

        if not await asyncio.to_thread(renew):
            return


async def process_claim(sessions, claim, adapter, image_importer=None):
    with sessions() as session:
        pn = session.get(PN, claim.pn_id)
        run = session.get(AgentRun, claim.run_id)
        state = {"pn": pn.pn_display, "threshold": run.threshold}
    heartbeat = asyncio.create_task(_heartbeat(sessions, claim))
    failed_node = "search"
    try:
        async with asyncio.timeout(600):
            async for update in build_graph(adapter, image_importer).astream(
                state, stream_mode="updates"
            ):
                for node, value in update.items():
                    state.update(value)
                    with sessions.begin() as session:
                        owned = owned_research(session, claim)
                        if owned is None:
                            return
                        run = owned[2]
                        run.steps = state["steps"]
                        run.cost_tokens = state.get("tokens", 0)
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
            # 资料补全独立提交，后续网页/图片服务失败不会撤销已经验证的文字结果。
            with sessions.begin() as session:
                if not apply_fields(
                    session,
                    claim,
                    {
                        "fields": state.get("fields", []),
                        "images": state.get("images", []),
                    },
                    complete=False,
                ):
                    return
            image_results = []
            for item in state.get("images", []):
                failed_node = "import_image"
                try:
                    if image_importer is None:
                        raise ResearchError("云端抓图尚未配置，候选资料已保留")
                    image_results.append(await image_importer.import_image(claim, item))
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
                        session, claim, "图片发现或抓取未完成；文字结果已保留，将按任务预算重试"
                    )
    except Exception as error:
        message = (
            str(error)
            if isinstance(error, ResearchError)
            else "补全任务超时"
            if isinstance(error, TimeoutError)
            else f"补全暂未完成（{type(error).__name__}）"
        )
        with sessions.begin() as session:
            owned = owned_research(session, claim)
            if owned is not None:
                owned[2].steps = [*owned[2].steps, {"node": failed_node, "error": message}]
                fail_research(session, claim, message)
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat


def run_once(sessions, adapter, *, threshold=0.7, image_importer=None) -> bool:
    with sessions.begin() as session:
        claim = claim_research(session, threshold)
    if claim is None:
        return False
    asyncio.run(process_claim(sessions, claim, adapter, image_importer))
    return True


def main():
    from app.agents.images import CloudResearchImages, HTTPWatermarkInspector
    from app.services.cloud_images import create_cloud_images
    from app.services.storage import create_storage

    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    database = Database(settings)
    storage = create_storage(settings)
    cloud = create_cloud_images(settings)
    importer = CloudResearchImages(
        database.sessions, cloud, storage, HTTPWatermarkInspector(settings)
    )
    adapter = create_research(settings)
    logger.info("AI 补全 worker 已启动")
    try:
        while not stopping.is_set():
            try:
                worked = run_once(
                    database.sessions,
                    adapter,
                    threshold=settings.ai_confidence_threshold,
                    image_importer=importer,
                )
            except SQLAlchemyError:
                logger.warning("AI 队列暂不可用，稍后重试")
                worked = False
            if not worked:
                stopping.wait(1)
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
