# InvenTree 1.7.6 (0a803ef), including its own Django models, migrations and audit log.
FROM inventree/inventree@sha256:f41bf1b301a50533a07a9d83450284b19cdde0a3e586e5f8048d0122e5d7521a
WORKDIR /home/inventree/src/backend/InvenTree
ENV DJANGO_SETTINGS_MODULE=shop_stock.settings \
    INVENTREE_DB_ENGINE=postgresql \
    INVENTREE_PLUGINS_ENABLED=false \
    INVENTREE_PLUGIN_NOINSTALL=true \
    INVENTREE_SITE_URL=http://inventree.local:8000 \
    INVENTREE_ALLOWED_HOSTS=inventree,localhost,127.0.0.1 \
    PYTHONDONTWRITEBYTECODE=1 XDG_CACHE_HOME=/tmp/cache
COPY shop_stock ./shop_stock
COPY entrypoint.sh ./shop-entrypoint.sh
ENTRYPOINT ["/bin/bash", "./shop-entrypoint.sh"]
CMD ["gunicorn", "--no-control-socket", "--bind=0.0.0.0:8000", "--workers=2", "--timeout=60", "InvenTree.wsgi:application"]
