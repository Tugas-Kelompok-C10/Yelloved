from decimal import Decimal
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, APITestCase

from item_matching.models import ItemOffer
from transactions.models import Transaction
from wanted_board.models import WantedPost

from .demo_seller import get_demo_seller
from .models import Item
from .test_photos import photo


class ItemAPITests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user(username='api-seller', email='seller@example.com')
        cls.other = users.create_user(username='api-other')
        cls.data = {
            'title': 'Kemeja untuk kampus', 'description': 'Linen putih', 'category': 'fashion',
            'condition': 'good', 'listing_type': 'sale', 'price': '45000.00',
            'location': 'Depok', 'image_url': 'https://example.com/photo.jpg',
        }
        cls.item = Item.objects.create(owner=cls.owner, **cls.data)
        cls.list_url = reverse('items_api:item_list')
        cls.detail_url = reverse('items_api:item_detail', args=[cls.item.pk])

    def authenticate(self, user):
        token, _ = Token.objects.get_or_create(user=user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')

    def test_item_favorite_requires_login_and_updates_only_current_account(self):
        url = reverse('items_api:item_favorite', args=[self.item.pk])
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.put(url, {'is_favorited': True}, format='json').status_code, 401)

        self.authenticate(self.other)
        self.assertJSONEqual(self.client.get(url).content, {'is_favorited': False})
        self.assertEqual(self.client.put(url, {'is_favorited': 'true'}, format='json').status_code, 400)
        for _ in range(2):
            response = self.client.put(url, {'is_favorited': True}, format='json')
            self.assertJSONEqual(response.content, {'is_favorited': True})
        self.assertJSONEqual(self.client.get(url).content, {'is_favorited': True})

        self.authenticate(self.owner)
        self.assertJSONEqual(self.client.get(url).content, {'is_favorited': False})
        self.authenticate(self.other)
        response = self.client.put(url, {'is_favorited': False}, format='json')
        self.assertJSONEqual(response.content, {'is_favorited': False})
        self.assertFalse(self.item.liked_by.exists())

    def create_item(self, **changes):
        return Item.objects.create(**{**self.data, 'owner': self.owner, **changes})

    def assert_public_item(self, payload):
        self.assertEqual(payload, {
            'id': self.item.pk, 'title': self.item.title, 'description': self.item.description,
            'category': 'fashion', 'condition': 'good', 'listing_type': 'sale',
            'price_display': 'Rp45.000', 'location': 'Depok', 'image_url': self.item.image_url,
            'status': 'available', 'detail_url': self.item.get_absolute_url(),
        })

    def test_list_preserves_public_json_and_shows_only_available_items(self):
        sold = self.create_item(status=Item.Status.SOLD)
        unavailable = self.create_item(status=Item.Status.UNAVAILABLE)
        response = self.client.get(self.list_url, HTTP_AUTHORIZATION='Token expired-token')
        self.assertEqual(response.status_code, 200)
        items = {entry['id']: entry for entry in response.json()}
        self.assert_public_item(items[self.item.pk])
        self.assertNotIn(sold.pk, items)
        self.assertNotIn(unavailable.pk, items)

    def test_search_title_and_description_with_choice_filters(self):
        self.create_item(category='home')
        self.create_item(condition='like_new')
        self.create_item(listing_type='free', price=None)
        filters = {'category': 'fashion', 'condition': 'good', 'listing_type': 'sale'}
        for query in ('  KEMEJA UNTUK KAMPUS  ', 'LINEN PUTIH'):
            with self.subTest(query=query):
                response = self.client.get(self.list_url, {**filters, 'q': query})
                self.assertEqual(response.status_code, 200)
                self.assertEqual([entry['id'] for entry in response.json()], [self.item.pk])

    def test_invalid_search_and_filters_return_json_errors(self):
        for field, value in (('q', 'x' * 201), ('category', 'invalid'),
                             ('condition', 'invalid'), ('listing_type', 'invalid')):
            with self.subTest(field=field):
                response = self.client.get(self.list_url, {field: value})
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json())

    def test_detail_is_public_and_exposes_only_catalogue_fields(self):
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload.pop('seller_id'), self.owner.pk)
        self.assertIs(payload.pop('accepts_offers'), True)
        self.assert_public_item(payload)

    def test_hidden_and_missing_details_return_404(self):
        sold = self.create_item(status=Item.Status.SOLD)
        unavailable = self.create_item(status=Item.Status.UNAVAILABLE)
        for pk in (sold.pk, unavailable.pk, 999999):
            with self.subTest(pk=pk):
                response = self.client.get(reverse('items_api:item_detail', args=[pk]))
                self.assertEqual(response.status_code, 404)

    def test_token_create_assigns_owner_and_uses_creation_defaults(self):
        self.authenticate(self.owner)
        response = self.client.post(self.list_url, {
            **self.data, 'owner': self.other.pk, 'owner_id': self.other.pk, 'status': 'sold',
            'source': 'dummyjson', 'external_id': 123, 'currency': 'USD',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        item = Item.objects.get(pk=response.json()['id'])
        self.assertEqual(item.owner, self.owner)
        self.assertEqual(item.status, Item.Status.AVAILABLE)
        self.assertEqual(item.price, Decimal('45000.00'))
        self.assertEqual(item.currency, 'IDR')
        self.assertEqual(item.source, 'user')
        self.assertIsNone(item.external_id)
        self.assertNotIn('owner', response.json())

    def test_create_uses_existing_price_and_photo_url_validation(self):
        self.authenticate(self.owner)
        for field, value in (('price', None), ('price', '-1'), ('image_url', 'file:///photo.jpg')):
            with self.subTest(field=field, value=value):
                response = self.client.post(self.list_url, {**self.data, field: value}, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json())
        self.assertEqual(Item.objects.filter(owner=self.owner).count(), 1)

    def test_patch_preserves_other_fields_and_allows_owner_to_manage_hidden_items(self):
        self.authenticate(self.owner)
        response = self.client.patch(self.detail_url, {
            'title': 'Kemeja diperbarui', 'status': 'sold', 'owner': self.other.pk,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'sold')
        self.item.refresh_from_db()
        self.assertEqual(self.item.title, 'Kemeja diperbarui')
        self.assertEqual(self.item.owner, self.owner)
        self.assertEqual(self.item.price, Decimal('45000.00'))
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)
        self.assertEqual(self.client.patch(self.detail_url, {'status': 'available'}, format='json').status_code, 200)
        self.assertEqual(self.client.get(self.detail_url).status_code, 200)

    def test_patch_validates_price_against_resulting_listing_type(self):
        self.authenticate(self.owner)
        for listing_type in ('free', 'swap'):
            with self.subTest(listing_type=listing_type):
                response = self.client.patch(self.detail_url, {
                    'listing_type': listing_type, 'price': '15.00',
                }, format='json')
                self.assertEqual(response.status_code, 200)
                self.item.refresh_from_db()
                self.assertIsNone(self.item.price)
                response = self.client.patch(self.detail_url, {'listing_type': 'sale'}, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('price', response.json())
                self.item.refresh_from_db()
                self.assertEqual(self.item.listing_type, listing_type)
        response = self.client.patch(self.detail_url, {'listing_type': 'sale', 'price': '15000'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['price_display'], 'Rp15.000')

    def test_photo_upload_and_replacement_use_the_existing_gallery(self):
        self.authenticate(self.owner)
        with TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(self.list_url, {
                **self.data, 'images': [photo(), photo('second.png', 'PNG')],
            }, format='multipart')
            self.assertEqual(response.status_code, 201)
            item = Item.objects.get(pk=response.json()['id'])
            url = reverse('items_api:item_detail', args=[item.pk])
            self.assertEqual(item.images.count(), 2)
            self.assertEqual(item.image.name, item.images.first().image.name)
            self.assertEqual(response.json()['image_url'], item.images.first().image.url)

            response = self.client.patch(url, {'title': 'Kemeja baru'}, format='json')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(item.images.count(), 2)

            response = self.client.patch(url, {'images': [photo('replacement.webp', 'WEBP')]}, format='multipart')
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['image_url'].endswith('/replacement.webp'))
            self.assertEqual(item.images.count(), 1)
            response = self.client.patch(url, {'images': []}, format='json')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['image_url'], item.image_url)
            item.refresh_from_db()
            self.assertFalse(item.image)
            self.assertFalse(item.images.exists())

    def test_invalid_uploads_are_rejected_without_updating_item(self):
        self.authenticate(self.owner)
        invalid_uploads = (
            [photo(f'{index}.jpg') for index in range(6)],
            [SimpleUploadedFile('fake.jpg', b'invalid photo')],
            [photo('renamed.jpg', 'GIF')],
            [SimpleUploadedFile('huge.jpg', b'x' * (5 * 1024 * 1024 + 1))],
        )
        for uploads in invalid_uploads:
            with self.subTest(photo=uploads[0].name):
                response = self.client.patch(self.detail_url, {
                    'title': 'Invalid update', 'images': uploads,
                }, format='multipart')
                self.assertEqual(response.status_code, 400)
                self.assertIn('images', response.json())
        self.item.refresh_from_db()
        self.assertEqual(self.item.title, self.data['title'])
        self.assertFalse(self.item.images.exists())

    def test_owner_can_delete_item(self):
        self.authenticate(self.owner)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 204)
        self.assertFalse(Item.objects.filter(pk=self.item.pk).exists())
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)

    def test_accepted_offer_protects_item_linked_to_transaction(self):
        post = WantedPost.objects.create(requester=self.other, title='Cari kemeja', budget=45000)
        offer = ItemOffer.objects.create(wanted_post=post, item=self.item, offerer=self.owner,
                                         status=ItemOffer.Status.ACCEPTED)
        Transaction.objects.create(accepted_offer=offer, buyer=self.other, seller=self.owner,
                                   order_id='ITEMS-API-ORDER', item_name=self.item.title, total_amount=45000)
        self.authenticate(self.owner)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 409)
        self.assertTrue(Item.objects.filter(pk=self.item.pk).exists())

    def test_guest_cannot_create_patch_or_delete(self):
        response = self.client.post(self.list_url, self.data, format='json')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response['WWW-Authenticate'], 'Token')
        self.assertEqual(self.client.patch(self.detail_url, {'title': 'Forbidden'}, format='json').status_code, 401)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 401)
        self.assertEqual(Item.objects.filter(owner=self.owner).count(), 1)

    def test_session_authentication_uses_csrf_protection(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        client.get(reverse('items:item_create'))
        csrf_token = client.cookies['csrftoken'].value
        self.assertEqual(client.patch(self.detail_url, {'title': 'Missing CSRF'}, format='json').status_code, 403)
        response = client.patch(self.detail_url, {'title': 'Session edit'}, format='json', HTTP_X_CSRFTOKEN=csrf_token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['title'], 'Session edit')

    def test_non_owner_cannot_patch_or_delete(self):
        self.authenticate(self.other)
        response = self.client.patch(self.detail_url, {'title': 'Forbidden'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 403)
        self.item.refresh_from_db()
        self.assertEqual(self.item.title, self.data['title'])

    def test_demo_items_are_readable_but_even_their_owner_cannot_change_them(self):
        demo_owner = get_demo_seller()
        demo_item = self.create_item(owner=demo_owner, external_id=567)
        legacy_item = self.create_item(owner=demo_owner, source='dummyjson')
        self.authenticate(demo_owner)
        for item in (demo_item, legacy_item):
            with self.subTest(item=item.pk):
                url = reverse('items_api:item_detail', args=[item.pk])
                self.assertEqual(self.client.get(url).status_code, 200)
                self.assertEqual(self.client.patch(url, {'title': 'Forbidden'}, format='json').status_code, 403)
                self.assertEqual(self.client.delete(url).status_code, 403)
                item.refresh_from_db()
                self.assertEqual(item.title, self.data['title'])
