from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from items.models import Item

from .models import CartItem, TransactionItem


class DirectCodTests(APITestCase):
    def test_direct_checkout_creates_order_without_using_cart(self):
        users = get_user_model()
        buyer = users.objects.create_user(username="buyer")
        seller = users.objects.create_user(username="seller")
        item = Item.objects.create(owner=seller, title="Lamp", price=50000)
        url = reverse("transactions:checkout_cod_api")
        data = {
            "item_id": item.pk,
            "cod_meeting_location": "Campus",
            "cod_meeting_time": (timezone.now() + timedelta(days=1)).isoformat(),
        }
        self.assertEqual(self.client.post(url, data, format="json").status_code, 401)
        self.client.force_authenticate(seller)
        self.assertEqual(self.client.post(url, data, format="json").status_code, 400)
        self.client.force_authenticate(buyer)
        result = self.client.post(url, data, format="json")
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(TransactionItem.objects.get().item, item)
        self.assertFalse(CartItem.objects.exists())
        self.assertEqual(self.client.post(url, data, format="json").status_code, 409)
