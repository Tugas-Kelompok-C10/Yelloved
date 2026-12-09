from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APITestCase

from items.models import Item

from .models import ItemRequest


class ItemRequestApiTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.seller = users.objects.create_user(username="seller")
        cls.buyer = users.objects.create_user(username="buyer")
        cls.item = Item.objects.create(
            owner=cls.seller, title="Desk lamp", category="electronics",
            condition="good", listing_type="sale", price=50000,
        )

    def setUp(self):
        self.url = reverse("item_matching:item_request_api", args=[self.item.pk])

    def authorize(self, user):
        if "knox" in settings.INSTALLED_APPS:
            from knox.models import AuthToken
            _, token = AuthToken.objects.create(user=user)
        else:
            from rest_framework.authtoken.models import Token
            token = Token.objects.create(user=user).key
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")

    def test_saves_sale_offer_and_rejects_duplicate(self):
        self.authorize(self.buyer)
        data = {"offer_price": "45000", "message": "Can we meet on campus?"}
        response = self.client.post(self.url, data, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        offer = ItemRequest.objects.get()
        self.assertEqual(offer.requester, self.buyer)
        self.assertEqual(offer.item, self.item)
        self.assertEqual(offer.offer_price, Decimal("45000"))
        self.assertEqual(offer.message, data["message"])
        self.assertEqual(response.data["id"], offer.pk)
        self.assertEqual(response.data["status"], "pending")
        self.assertEqual(self.client.post(self.url, data, format="json").status_code, 400)
        self.assertEqual(ItemRequest.objects.count(), 1)

    def test_requires_login(self):
        self.assertEqual(self.client.post(self.url, {}, format="json").status_code, 401)
        self.assertFalse(ItemRequest.objects.exists())

    def test_rejects_own_listing(self):
        self.authorize(self.seller)
        self.assertEqual(self.client.post(self.url, {}, format="json").status_code, 400)
        self.assertFalse(ItemRequest.objects.exists())

    def test_rejects_unavailable_listing(self):
        self.authorize(self.buyer)
        Item.objects.filter(pk=self.item.pk).update(status=Item.Status.SOLD)
        self.assertEqual(self.client.post(self.url, {}, format="json").status_code, 409)
        self.assertFalse(ItemRequest.objects.exists())

    def test_swap_choices_only_include_own_available_items(self):
        self.authorize(self.buyer)
        Item.objects.filter(pk=self.item.pk).update(listing_type=Item.ListingType.SWAP)
        owned = Item.objects.create(owner=self.buyer, title="Notebook")
        other = Item.objects.create(owner=self.seller, title="Spare lamp")
        response = self.client.get(self.url)
        self.assertEqual(response.data, {"offered_items": [{"id": owned.pk, "title": owned.title}]})
        self.assertEqual(self.client.post(self.url, {"offered_item": other.pk}, format="json").status_code, 400)
        self.assertEqual(self.client.post(self.url, {"offered_item": owned.pk}, format="json").status_code, 201)
        self.assertEqual(ItemRequest.objects.get().offered_item, owned)

    def test_seller_can_accept_buyer_request_from_dashboard(self):
        self.authorize(self.buyer)
        response = self.client.post(self.url, {"offer_price": "45000"}, format="json")
        self.assertEqual(response.status_code, 201)
        offer_id = response.data["id"]
        accept_url = reverse("item_matching:request_accept_api", args=[offer_id])
        self.assertEqual(self.client.post(accept_url).status_code, 409)
        self.authorize(self.seller)
        dashboard = self.client.get(reverse("item_matching:dashboard_api"), {"tab": "incoming"})
        self.assertEqual([entry["id"] for entry in dashboard.data["results"]], [offer_id])
        self.assertEqual(self.client.post(accept_url).data["status"], "accepted")
        self.assertEqual(ItemRequest.objects.get(pk=offer_id).status, "accepted")

    def test_home_matches_only_use_the_viewers_items_or_posts(self):
        from wanted_board.models import WantedPost
        post = WantedPost.objects.create(
            requester=self.buyer, title="Desk lamp", category="electronics",
            budget=60000,
        )
        url = reverse("item_matching:home_suggestions_api")
        self.assertEqual(self.client.get(url).status_code, 401)
        for user, kind in [(self.buyer, "item"), (self.seller, "wanted")]:
            self.authorize(user)
            results = self.client.get(url).data
            self.assertEqual([(row["item_id"], row["wanted_id"], row["kind"]) for row in results],
                             [(self.item.pk, str(post.pk), kind)])
