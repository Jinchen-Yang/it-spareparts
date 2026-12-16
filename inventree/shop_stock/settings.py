"""Private warehouse overlay for the pinned InvenTree distribution."""

import os

from InvenTree.settings import *  # noqa: F403

INSTALLED_APPS = [*INSTALLED_APPS, "shop_stock"]  # noqa: F405
ROOT_URLCONF = "shop_stock.urls"
# Don't expose InvenTree's general-purpose UI/API, public endpoints or remote auth.
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "audit.middleware.InvenTreeAuditlogMiddleware",
]
SHOP_STOCK_TOKEN = os.environ.get("SHOP_STOCK_TOKEN", "")
if (
    len(SHOP_STOCK_TOKEN) < 32
    or not SHOP_STOCK_TOKEN.isascii()
    or not SHOP_STOCK_TOKEN.isprintable()
    or " " in SHOP_STOCK_TOKEN
):
    raise RuntimeError("Configure SHOP_STOCK_TOKEN (at least 32 ASCII characters)")
if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":  # noqa: F405
    raise RuntimeError("Warehouse transactions require PostgreSQL")
DEBUG = False
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024
CSRF_FAILURE_VIEW = "django.views.csrf.csrf_failure"
