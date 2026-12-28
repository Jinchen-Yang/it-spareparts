"""Strict service payload validation. In particular, JSON booleans aren't counts."""

from uuid import UUID

MAX_QTY = 399_960
MAX_SERIALS = 500
ORDER_ACTIONS = {"reserve", "release", "ship"}
HOLD = "HOLD"


class Problem(Exception):
    def __init__(self, code, detail, status=409):
        self.code = code
        self.detail = detail
        self.status = status
        super().__init__(detail)


def check(condition, detail="请核对请求字段和取值"):
    if not condition:
        raise Problem("invalid_input", detail, 422)


def fields(body, required, optional=""):
    check(isinstance(body, dict))
    check(set(required.split()) <= body.keys() <= set((required + " " + optional).split()))


def uid(value):
    check(isinstance(value, str))
    try:
        return UUID(value)
    except ValueError as exc:
        raise Problem("invalid_identity", "标识须为 UUID", 422) from exc


def string(value, maximum, *, allow_empty=False):
    check(isinstance(value, str) and len(value) <= maximum and chr(0) not in value)
    value = value.strip()
    check(value or allow_empty, "请填写完整信息")
    return value


def location(value, *, allow_empty=False):
    code = string(value, 80, allow_empty=allow_empty)
    check(code.isprintable() or not code, "库位包含无效字符")
    return HOLD if code.upper() == HOLD else code


def quantity(value, *, count=False):
    check(type(value) is int and (0 if count else 1) <= value <= MAX_QTY, "件数须是范围内整数")
    return value


def serials(raw):
    check(isinstance(raw, list) and len(raw) <= MAX_SERIALS, "单次最多登记 500 个序列号")
    result = [string(x, 100) for x in raw]
    check(
        all(x.isprintable() for x in result) and len(result) == len(set(result)), "序列号重复或无效"
    )
    return result


def receipt_payload(body):
    return dict(request_id=uid(body["request_id"]), actor=string(body["actor"], 100))


def physical(body, *, action="receive"):
    return dict(
        sku_id=uid(body["sku_id"]),
        quantity=quantity(body["quantity"], count=action == "count"),
        location=location(body["location"], allow_empty=action in ORDER_ACTIONS),
        serials=serials(body.get("serials", [])),
    )


def binding(body):
    fields(body, "request_id actor pn_id pn good_sku_id bad_sku_id tracked", "opening")
    check(type(body["tracked"]) is bool)
    good, bad = uid(body["good_sku_id"]), uid(body["bad_sku_id"])
    check(good != bad, "两档 SKU 不可相同")
    entries = body.get("opening", [])
    check(isinstance(entries, list) and len(entries) <= 2)
    opening = {}
    for entry in entries:
        fields(entry, "sku_id location quantity", "serials")
        spec = physical(entry)
        sku_id = spec.pop("sku_id")
        check(sku_id in (good, bad) and sku_id not in opening, "期初库存须按本 PN 好坏两档填写")
        opening[sku_id] = spec
    return dict(
        **receipt_payload(body),
        pn_id=uid(body["pn_id"]),
        pn=string(body["pn"], 1000),
        grades={"good": good, "bad": bad},
        tracked=body["tracked"],
        opening=opening,
    )


def command(body):
    fields(
        body,
        "request_id actor sku_id action quantity location notes expected_version",
        "destination serials reservation_id",
    )
    action = string(body["action"], 20)
    check(action in ORDER_ACTIONS | {"receive", "issue", "count", "transfer", "regrade"})
    version = body["expected_version"]
    check(type(version) is int and version >= 0, "请提供最新库存版本")
    spec = physical(body, action=action)
    destination = location(body.get("destination", ""), allow_empty=True)
    check(bool(destination) == (action == "transfer"), "仅移库需要目标库位")
    check(not destination or destination != spec["location"], "请选择不同的库位")
    order = string(body.get("reservation_id", ""), 160, allow_empty=True)
    check(bool(order) == (action in ORDER_ACTIONS), "仅订单操作需要订单行号")
    if order:
        check(not spec["serials"] and not spec["location"], "订单按库存服务的分配明细办理")
    return dict(
        **receipt_payload(body),
        **spec,
        action=action,
        expected_version=version,
        notes=string(body["notes"], 300),
        destination=destination,
        reservation_id=order,
    )
