from django.db import migrations, models


def record_existing_orders(apps, schema_editor):
    """Pending and paid orders hold their stock, which is the default.

    A cancelled order is recorded as returned. The shopper's cancel and the expiry job did return it. A staff cancel
    in the admin didn't, and nothing tells the two apart, so this picks the one that never returns stock twice.
    """
    Order = apps.get_model("store", "Order")
    orders = Order.objects.using(schema_editor.connection.alias)
    orders.filter(status="cancelled").update(stock_state="returned")
    orders.filter(status="shipped").update(stock_state="shipped")


class Migration(migrations.Migration):

    dependencies = [
        ("store", "0005_payment_refunded_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="stock_state",
            field=models.CharField(
                choices=[("held", "Held"), ("returned", "Returned"), ("shipped", "Shipped")],
                default="held",
                editable=False,
                max_length=10,
            ),
        ),
        migrations.RunPython(record_existing_orders, migrations.RunPython.noop),
    ]
