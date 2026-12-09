from django.db import migrations


def mark_paid_items_sold(apps, schema_editor):
    Transaction = apps.get_model('transactions', 'Transaction')
    TransactionItem = apps.get_model('transactions', 'TransactionItem')
    Item = apps.get_model('items', 'Item')
    db = schema_editor.connection.alias
    paid_orders = Transaction.objects.using(db).filter(
        payment_status='paid', transaction_status='completed',
    ).values_list('pk', flat=True)
    item_ids = TransactionItem.objects.using(db).filter(
        transaction_id__in=paid_orders, item_id__isnull=False,
    ).values_list('item_id', flat=True).distinct()
    Item.objects.using(db).filter(pk__in=item_ids).exclude(status='sold').update(status='sold')


class Migration(migrations.Migration):
    dependencies = [
        ('items', '0009_itemimage'),
        ('transactions', '0007_link_existing_accepted_offers'),
    ]

    operations = [migrations.RunPython(mark_paid_items_sold, migrations.RunPython.noop)]
