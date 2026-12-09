import tempfile
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from knox.models import AuthToken
from rest_framework.test import APIClient, APITestCase

from .models import Conversation, Message
from .rate_limits import MessageRateLimited


class ChatMobileApiTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.alice = User.objects.create_user(username="api-alice")
        self.bob = User.objects.create_user(username="api-bob")
        self.outsider = User.objects.create_user(username="api-outsider")
        self.alice_client = self._client_for(self.alice)
        self.bob_client = self._client_for(self.bob)
        self.outsider_client = self._client_for(self.outsider)

    def _client_for(self, user):
        _, token = AuthToken.objects.create(user=user)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        return client

    def _start(self):
        response = self.alice_client.post(
            reverse("chat:api_start_conversation"), {"peer_id": self.bob.pk}, format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.data["id"]

    def _send(self, client, conversation_id, body="Hello", client_id=None):
        return client.post(
            reverse("chat:api_messages", args=[conversation_id]),
            {"body": body, "client_id": str(client_id or uuid.uuid4())}, format="json",
        )

    def test_authentication_and_invalid_peer(self):
        self.assertEqual(APIClient().get(reverse("chat:api_conversations")).status_code, 401)
        self.assertEqual(APIClient().get(reverse("chat:api_notifications")).status_code, 401)
        start = reverse("chat:api_start_conversation")
        self.assertEqual(APIClient().post(start, {"peer_id": self.bob.pk}, format="json").status_code, 401)
        self.assertEqual(self.alice_client.post(start, {"peer_id": self.alice.pk}, format="json").status_code, 404)
        self.assertEqual(self.alice_client.post(start, {"peer_id": 99999}, format="json").status_code, 404)

    def test_start_list_and_invalid_cursor(self):
        conversation_id = self._start()
        self.assertEqual(self._start(), conversation_id)
        self.assertEqual(Conversation.objects.count(), 1)
        inbox = self.alice_client.get(reverse("chat:api_conversations"))
        self.assertEqual(inbox.status_code, 200)
        self.assertEqual(inbox.data["conversations"][0]["peer_id"], self.bob.pk)
        self.assertIsNone(inbox.data["next_cursor"])
        invalid = self.alice_client.get(reverse("chat:api_conversations"), {"cursor": "bad"})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(self.outsider_client.get(reverse("chat:api_conversations")).data["conversations"], [])

    def test_send_retry_history_and_validation(self):
        conversation_id = self._start()
        url = reverse("chat:api_messages", args=[conversation_id])
        self.assertEqual(self.alice_client.post(url, {"body": " ", "client_id": str(uuid.uuid4())}, format="json").status_code, 400)
        token = uuid.uuid4()
        first = self._send(self.alice_client, conversation_id, client_id=token)
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(self._send(self.alice_client, conversation_id, body="Do not replace", client_id=token).status_code, 200)
        self.assertEqual(Message.objects.count(), 1)
        self.assertEqual(Message.objects.get().body, "Hello")
        history = self.bob_client.get(url)
        self.assertEqual(history.data["messages"][0]["body"], "Hello")
        self.assertTrue(history.data["messages"][0]["unread"])
        self.assertEqual(self.bob_client.get(url, {"after": 0}).data["messages"][0]["body"], "Hello")
        self.assertEqual(self.bob_client.get(url, {"resolve": str(token)}).data["messages"][0]["id"], str(token))
        for query in ({"after": "bad"}, {"before": "bad"}, {"resolve": "bad"}):
            self.assertEqual(self.bob_client.get(url, query).status_code, 400)
        self.assertEqual(self.outsider_client.get(url).status_code, 404)
        self.assertEqual(self.outsider_client.post(url, {"body": "No", "client_id": str(uuid.uuid4())}, format="json").status_code, 404)

    def test_send_token_cannot_cross_senders(self):
        conversation_id = self._start()
        token = uuid.uuid4()
        self.assertEqual(self._send(self.alice_client, conversation_id, client_id=token).status_code, 201)
        self.assertEqual(self._send(self.bob_client, conversation_id, client_id=token).status_code, 409)

    def test_notifications_and_mark_read_only_incoming(self):
        conversation_id = self._start()
        message_id = self._send(self.bob_client, conversation_id).data["entry"]["id"]
        notifications = self.alice_client.get(reverse("chat:api_notifications"))
        self.assertEqual(notifications.data["unread"], 1)
        read_url = reverse("chat:api_mark_read", args=[conversation_id])
        self.assertEqual(self.alice_client.post(read_url, {"ids": ["bad"]}, format="json").status_code, 400)
        self.assertEqual(self.outsider_client.post(read_url, {}, format="json").status_code, 404)
        self.assertEqual(self.bob_client.post(read_url, {"ids": [message_id]}, format="json").data["read"], 0)
        self.assertEqual(self.alice_client.post(read_url, {"ids": [message_id]}, format="json").data["read"], 1)
        self.assertEqual(self.alice_client.get(reverse("chat:api_notifications")).data["unread"], 0)

    def test_edit_delete_revision_and_ownership(self):
        conversation_id = self._start()
        original = self._send(self.alice_client, conversation_id).data["entry"]
        edit = reverse("chat:api_message_action", args=[original["id"], "edit"])
        delete = reverse("chat:api_message_action", args=[original["id"], "delete"])
        self.assertEqual(self.bob_client.post(edit, {"body": "Wrong", "revision": original["revision"]}, format="json").status_code, 404)
        self.assertEqual(self.alice_client.post(edit, {"body": " ", "revision": original["revision"]}, format="json").status_code, 400)
        changed = self.alice_client.post(edit, {"body": "Updated", "revision": original["revision"]}, format="json")
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(changed.data["entry"]["body"], "Updated")
        self.assertEqual(self.alice_client.post(edit, {"body": "Stale", "revision": original["revision"]}, format="json").status_code, 409)
        self.assertEqual(self.alice_client.post(delete, {"revision": "bad"}, format="json").status_code, 400)
        deleted = self.alice_client.post(delete, {"revision": changed.data["entry"]["revision"]}, format="json")
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.data["entry"]["deleted"])
        self.assertEqual(deleted.data["entry"]["body"], "")
        self.assertEqual(self.alice_client.post(delete, {"revision": deleted.data["entry"]["revision"]}, format="json").status_code, 409)

    def test_rate_limit_response_keeps_message_unsent(self):
        conversation_id = self._start()
        with patch("chat.api_views.check_message_limit", side_effect=MessageRateLimited(12)):
            response = self._send(self.alice_client, conversation_id)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "12")
        self.assertFalse(Message.objects.exists())

    def test_attachment_requires_participation(self):
        conversation_id = self._start()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        storage = patch.object(Message._meta.get_field("attachment"), "storage", FileSystemStorage(location=directory.name))
        storage.start()
        self.addCleanup(storage.stop)
        url = reverse("chat:api_messages", args=[conversation_id])
        sent = self.alice_client.post(url, {"body": "", "client_id": str(uuid.uuid4()),
            "attachment": SimpleUploadedFile("note.txt", b"Hello")}, format="multipart")
        self.assertEqual(sent.status_code, 201, sent.content)
        attachment = reverse("chat:api_attachment", args=[sent.data["entry"]["id"]])
        self.assertEqual(self.outsider_client.get(attachment).status_code, 404)
        download = self.bob_client.get(attachment)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(b"".join(download.streaming_content), b"Hello")
        self.assertEqual(download["Cache-Control"], "private, no-store")
