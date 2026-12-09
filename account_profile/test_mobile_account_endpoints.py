from django.contrib.auth import get_user_model
from django.urls import reverse
from knox.models import AuthToken
from rest_framework.test import APIClient, APITestCase


class MobileAccountEndpointsTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="mobile_profile_owner", password="old-password-123",
            email="before@example.com",
        )
        _, token = AuthToken.objects.create(user=self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")

    def test_profile_email_round_trip_and_unique_validation(self):
        url = reverse("account_profile:mobile_profile")
        self.assertEqual(self.client.get(url).data["email"], "before@example.com")
        response = self.client.patch(url, {"first_name": "Cindy", "email": "after@example.com"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["email"], "after@example.com")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "after@example.com")

        get_user_model().objects.create_user(username="other", email="used@example.com")
        response = self.client.patch(url, {"email": "USED@example.com"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_addresses_crud_with_token_authentication(self):
        url = reverse("account_profile:mobile_addresses")
        self.assertEqual(self.client.get(url).status_code, 200)
        payload = {
            "label": "Home", "recipient_name": "Cindy", "phone_number": "08123456789",
            "street_address": "Jl. Margonda", "city": "Depok",
            "province": "West Java", "postal_code": "16424", "is_default": True,
        }
        created = self.client.post(url, payload, format="json")
        self.assertEqual(created.status_code, 201, created.content)
        pk = created.json()["id"]
        self.assertEqual(self.client.get(url).json()["results"][0]["id"], pk)
        detail = reverse("account_profile:mobile_address_detail", args=[pk])
        changed = self.client.patch(detail, {"city": "Bogor"}, format="json")
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(changed.json()["city"], "Bogor")
        default = reverse("account_profile:mobile_address_default", args=[pk])
        self.assertEqual(self.client.post(default, {}, format="json").status_code, 200)
        self.assertEqual(self.client.delete(detail).status_code, 200)
        self.assertEqual(self.client.get(url).json()["results"], [])

    def test_change_password_revokes_token(self):
        url = reverse("account_profile:mobile_change_password")
        response = self.client.post(url, {
            "old_password": "old-password-123", "new_password1": "new-password-789",
            "new_password2": "new-password-789",
        }, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("new-password-789"))
        self.assertEqual(self.client.get(reverse("account_profile:mobile_profile")).status_code, 401)
