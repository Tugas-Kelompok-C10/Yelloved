"""DRF endpoints for the existing chat models and rules."""
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .forms import MessageEditForm, MessageForm
from .models import Conversation, Message
from .rate_limits import MessageRateLimited, check_message_limit, locked_send_quota
from .views import _conversation_list, _entry, _pair, _valid_uuid


def _conversation_data(row):
    return {
        "id": str(row["id"]),
        "peer_id": row["peer"].pk,
        "name": row["peer"].get_full_name() or row["peer"].username,
        "preview": row["preview"][:80],
        "unread": row["unread"],
        "updated_at": row["recent_at"].isoformat(),
    }


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def conversation_list(request):
    before = None
    token = request.query_params.get("cursor")
    if token:
        try:
            cursor = signing.loads(token, salt="chat.inbox")
            if cursor["user"] != request.user.pk or not _valid_uuid(cursor["id"]):
                raise ValueError
            stamp = parse_datetime(cursor["stamp"])
            if stamp is None or timezone.is_naive(stamp):
                raise ValueError
            before = stamp, cursor["id"]
        except (signing.BadSignature, ValueError, TypeError, KeyError):
            raise ValidationError({"cursor": "Invalid conversation page. Reload Chat."})
    rows = _conversation_list(request.user, limit=51, before=before)
    more = len(rows) > 50
    rows = rows[:50]
    next_cursor = signing.dumps({"user": request.user.pk, "stamp": rows[-1]["recent_at"].isoformat(),
                                 "id": str(rows[-1]["id"])}, salt="chat.inbox") if more else None
    return Response({"conversations": [_conversation_data(row) for row in rows], "next_cursor": next_cursor})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def start_conversation(request):
    peer_id = request.data.get("peer_id")
    peer = get_object_or_404(get_user_model().objects.filter(is_active=True).exclude(pk=request.user.pk), pk=peer_id)
    conversation, _ = Conversation.objects.get_or_create(**_pair(request.user, peer))
    latest = conversation.messages.order_by("-created_at", "-pk").first()
    preview = ""
    if latest:
        preview = latest.body or (
            f"Attachment: {latest.attachment_name}"
            if latest.attachment_name
            else "Message deleted."
        )
    row = {
        "id": conversation.pk,
        "peer": peer,
        "preview": preview,
        "unread": conversation.messages.filter(read_at__isnull=True, deleted_at__isnull=True)
            .exclude(sender=request.user).count(),
        "recent_at": latest.created_at if latest else conversation.created_at,
    }
    return Response(_conversation_data(row))


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def messages(request, conversation_id):
    conversation = get_object_or_404(Conversation.objects.filter(
        Q(first_user=request.user) | Q(second_user=request.user)), pk=conversation_id)
    entries = conversation.messages
    if request.method == "GET":
        version = conversation.sync_version
        if "resolve" in request.query_params:
            ids = request.query_params["resolve"].split(",")
            if not ids or len(ids) > 50 or not all(_valid_uuid(value) for value in ids):
                raise ValidationError({"resolve": "Invalid retry message selection."})
            rows = entries.filter(pk__in=ids)
            return Response({"messages": [_entry(row, request.user) for row in rows]})
        if "after" in request.query_params:
            try:
                after = int(request.query_params["after"])
                if after < 0 or after > version: raise ValueError
            except ValueError:
                raise ValidationError({"after": "Invalid history cursor. Reload the conversation."})
            batch = list(entries.filter(sync_version__gt=after).order_by("sync_version")[:101])
            more = len(batch) > 100
            batch = batch[:100]
            return Response({"messages": [_entry(row, request.user) for row in batch],
                "sync_cursor": batch[-1].sync_version if more else max(version, batch[-1].sync_version if batch else after),
                "has_more_changes": more})
        before = request.query_params.get("before")
        if before:
            cursor = entries.filter(pk=before).first() if _valid_uuid(before) else None
            if not cursor: raise ValidationError({"before": "That message page is unavailable. Refresh the chat."})
            entries = entries.filter(Q(created_at__lt=cursor.created_at) | Q(created_at=cursor.created_at, pk__lt=cursor.pk))
        batch = list(entries.order_by("-created_at", "-pk")[:51])
        has_older = len(batch) > 50
        batch = list(reversed(batch[:50]))
        return Response({"messages": [_entry(row, request.user) for row in batch],
            "has_older": has_older, "sync_cursor": version})

    form = MessageForm(request.data, request.FILES)
    if not form.is_valid():
        raise ValidationError(form.errors.get_json_data())
    written = None
    try:
        with locked_send_quota(request.user), transaction.atomic():
            previous = Message.objects.filter(pk=form.cleaned_data["client_id"]).first()
            if previous:
                if previous.sender_id != request.user.pk or previous.conversation_id != conversation.pk:
                    return Response({"detail": "This send token belongs to a different message."}, status=409)
                return Response({"entry": _entry(previous, request.user)})
            check_message_limit(request.user)
            Conversation.objects.filter(pk=conversation.pk).update(sync_version=F("sync_version") + 1)
            conversation.refresh_from_db(fields=["sync_version"])
            message = Message.objects.create(pk=form.cleaned_data["client_id"], conversation=conversation,
                sender=request.user, body=form.cleaned_data["body"], sync_version=conversation.sync_version,
                created_version=conversation.sync_version)
            upload = form.cleaned_data.get("attachment")
            if upload:
                message.attachment.save(upload.name, upload, save=False)
                written = message.attachment.name
                message.attachment_name = upload.chat_display_name
                message.attachment_type = upload.chat_content_type
                message.save(update_fields=["attachment", "attachment_name", "attachment_type"])
    except MessageRateLimited as error:
        return Response({"detail": error.message, "retry_after": error.retry_after}, status=429,
                        headers={"Retry-After": str(error.retry_after)})
    except OSError:
        if written:
            Message._meta.get_field("attachment").storage.delete(written)
        return Response({"detail": "Attachment could not be saved."}, status=503)
    return Response({"entry": _entry(message, request.user)}, status=status.HTTP_201_CREATED)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def notifications(request):
    incoming = Message.objects.filter(Q(conversation__first_user=request.user) | Q(conversation__second_user=request.user),
        read_at__isnull=True, deleted_at__isnull=True).exclude(sender=request.user)
    return Response({"unread": incoming.count(), "conversations": [{
        "peer_id": row["peer"].pk, "name": row["peer"].get_full_name() or row["peer"].username,
        "preview": row["preview"][:100], "unread": row["unread"]}
        for row in _conversation_list(request.user, limit=3)]})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mark_read(request, conversation_id):
    conversation = get_object_or_404(Conversation.objects.filter(
        Q(first_user=request.user) | Q(second_user=request.user)), pk=conversation_id)
    ids = request.data.get("ids", [])
    if isinstance(ids, str): ids = [ids]
    if ids and (len(ids) > 50 or not all(_valid_uuid(value) for value in ids)):
        raise ValidationError({"ids": "Select up to 50 valid message IDs."})
    rows = conversation.messages.filter(read_at__isnull=True, deleted_at__isnull=True).exclude(sender=request.user)
    if ids: rows = rows.filter(pk__in=ids)
    return Response({"read": rows.update(read_at=timezone.now())})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def message_action(request, pk, action):
    message = Message.objects.filter(Q(conversation__first_user=request.user) | Q(conversation__second_user=request.user),
        pk=pk, sender=request.user).first()
    if not message: return Response({"detail": "Message unavailable or not yours."}, status=404)
    if action not in ("edit", "delete"): return Response({"detail": "Unknown action."}, status=404)
    if message.deleted_at: return Response({"detail": "Message was deleted."}, status=409)
    if action == "edit":
        form = MessageEditForm(request.data)
        if not form.is_valid(): raise ValidationError(form.errors.get_json_data())
        revision = form.cleaned_data["revision"]
        changes = {"body": form.cleaned_data["body"], "edited_at": timezone.now()}
    else:
        revision = parse_datetime(str(request.data.get("revision", "")))
        if not revision or timezone.is_naive(revision): raise ValidationError({"revision": "Send a valid revision."})
        changes = {"body": "", "edited_at": timezone.now(), "deleted_at": timezone.now(),
                   "attachment": "", "attachment_name": "", "attachment_type": ""}
    attachment_file = message.attachment.name
    with transaction.atomic():
        Conversation.objects.filter(pk=message.conversation_id).update(sync_version=F("sync_version") + 1)
        version = Conversation.objects.values_list("sync_version", flat=True).get(pk=message.conversation_id)
        updated = Message.objects.filter(pk=message.pk, edited_at=revision, deleted_at__isnull=True).update(**changes, sync_version=version)
    if not updated: return Response({"detail": "Message changed elsewhere. Refresh and retry."}, status=409)
    if action == "delete" and attachment_file:
        from .signals import remove_attachment
        transaction.on_commit(lambda: remove_attachment(attachment_file))
    message.refresh_from_db()
    return Response({"entry": _entry(message, request.user)})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def attachment(request, pk):
    from django.http import FileResponse, Http404
    message = get_object_or_404(Message.objects.filter(
        Q(conversation__first_user=request.user) | Q(conversation__second_user=request.user)),
        pk=pk, deleted_at__isnull=True)
    if not message.attachment:
        raise Http404("Attachment unavailable")
    try:
        stream = message.attachment.open("rb")
    except OSError as error:
        raise Http404("Attachment unavailable") from error
    response = FileResponse(stream, as_attachment=True, filename=message.attachment_name,
                            content_type=message.attachment_type)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response
