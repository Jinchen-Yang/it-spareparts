import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("shop_stock", "0001_initial")]
    operations = [
        migrations.AddField(
            model_name="product",
            name="binding",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                to="shop_stock.receipt",
            ),
        ),
    ]
