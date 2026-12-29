"""按当前身份列出和读取业务技能剧本。"""

from sqlalchemy.orm import Session

from app import security
from app.agent import skills

LIST_SKILLS = {
    "type": "function",
    "function": {
        "name": "list_skills",
        "description": (
            "列出你（按当前登录角色）可用的业务技能剧本：采购批量计划分析、老板经营速览、"
            "配件行情简报、维保成本与预算检查等。接到复杂/多步的业务任务时先看这里有没有现成打法。"
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

GET_SKILL = {
    "type": "function",
    "function": {
        "name": "get_skill",
        "description": (
            "获取指定技能的完整剧本：你的身份背景、建议的数据获取路径（用哪些工具、拿到什么）、"
            "分析框架、输出建议。剧本是指导不是死流程——结合用户实际问题灵活裁剪。"
        ),
        "parameters": {
            "type": "object",
            "properties": {"skill": {"type": "string",
                                     "description": "技能 id，来自 list_skills"}},
            "required": ["skill"],
        },
    },
}


def _list_skills(db: Session, args: dict, ctx: security.UserContext) -> dict:
    return {"skills": skills.available(ctx)}


def _get_skill(db: Session, args: dict, ctx: security.UserContext) -> dict:
    return skills.get(str(args.get("skill", "")).strip(), ctx)
