from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from items.models import Item


class MobileProfileTabsTests(APITestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="profile_owner", password="test-pass-123")
        other = user_model.objects.create_user(username="other_seller", password="test-pass-123")
        self.owned_item = Item.objects.create(
            owner=self.user, title="My lamp", description="Lamp", category="home",
            condition="good", listing_type="free", location="Depok",
        )
        self.favorite = Item.objects.create(
            owner=other, title="Favorite book", description="Book", category="books",
            condition="good", listing_type="free", location="Kukusan",
        )
        self.favorite.liked_by.add(self.user)
        Item.objects.create(
            owner=self.user, title="Imported item", description="Imported", category="books",
            condition="good", listing_type="free", location="Depok", source="dummyjson",
        )

    def test_profile_tabs_require_authentication(self):
        for name in ("mobile_profile_items", "mobile_profile_favorites", "mobile_profile_reviews"):
            with self.subTest(name=name):
                response = APIClient().get(reverse(f"account_profile:{name}"))
                self.assertEqual(response.status_code, 401)

    def test_profile_tabs_match_the_website_and_mobile_json(self):
        self.client.force_authenticate(user=self.user)
        profile = self.client.get(reverse("account_profile:mobile_profile"))
        self.assertEqual(profile.status_code, 200)
        self.assertEqual(profile.data["username"], self.user.username)

        posted = self.client.get(reverse("account_profile:mobile_profile_items"))
        self.assertEqual(posted.status_code, 200)
        self.assertEqual([item["id"] for item in posted.data["results"]], [self.owned_item.id])
        self.assertEqual(posted.data["results"][0]["price_display"], "Gratis")
        self.assertIn("image_url", posted.data["results"][0])

        favorites = self.client.get(reverse("account_profile:mobile_profile_favorites"))
        self.assertEqual(favorites.status_code, 200)
        self.assertEqual([item["id"] for item in favorites.data["results"]], [self.favorite.id])

        reviews = self.client.get(reverse("account_profile:mobile_profile_reviews"))
        self.assertEqual(reviews.status_code, 200)
        self.assertEqual(reviews.data, {
            "review_score": None, "review_count": 0, "reviews": [],
        })
