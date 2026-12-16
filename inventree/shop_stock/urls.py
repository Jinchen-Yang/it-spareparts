"""Private service API. No stock mutation view is reachable except bind/command."""

import json
import secrets
from functools import wraps

from django.conf import settings
from django.core.exceptions import RequestDataTooBig, ValidationError
from django.db import IntegrityError, connection
from django.http import JsonResponse
from django.urls import path
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from . import ledger
from .contract import Problem


@require_safe
def health(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok"})


def endpoint(fn):
    @never_cache
    @require_POST
    @wraps(fn)
    def view(request):
        provided = request.headers.get("Authorization", "").encode()
        expected = ("Bearer " + settings.SHOP_STOCK_TOKEN).encode()
        if not secrets.compare_digest(provided, expected):
            return JsonResponse({"code": "forbidden", "detail": "服务身份校验失败"}, status=403)
        if request.content_type != "application/json":
            return JsonResponse({"code": "invalid_request", "detail": "仅接受 JSON"}, status=400)
        try:
            body = json.loads(request.body)
            return JsonResponse(fn(body))
        except Problem as exc:
            return JsonResponse({"code": exc.code, "detail": exc.detail}, status=exc.status)
        except (ValueError, RequestDataTooBig, RecursionError):
            return JsonResponse({"code": "invalid_request", "detail": "无效请求"}, status=400)
        except ValidationError:
            return JsonResponse({"code": "invalid_stock", "detail": "请核对库存字段"}, status=422)
        except IntegrityError:
            return JsonResponse(
                {"code": "conflict", "detail": "库存数据冲突，请核对原单"}, status=409
            )

    return view


urlpatterns = [
    path("healthz", health),
    path("v1/bind", endpoint(ledger.bind)),
    path("v1/binding", endpoint(ledger.binding)),
    path("v1/command", endpoint(ledger.command)),
    path("v1/balances", endpoint(ledger.balances)),
    path("v1/history", endpoint(ledger.history)),
]
