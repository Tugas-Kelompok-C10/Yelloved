from rest_framework.exceptions import APIException, PermissionDenied
from wanted_board.models import WantedPost
from . import services
from .forms import ItemOfferForm
from .matching import evaluate, suggest_items_for_wanted, suggest_wanted_for_item
from .models import ItemOffer, ItemRequest
from .serializers import ItemOfferSerializer, ItemRequestSerializer, MatchSerializer
from .services import MatchingError
from .tabs import TAB_KEYS

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from items.models import Item

from .forms import ItemRequestForm, _own_available_items


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def item_request(request, item_id):
    # Uses the project's DRF authentication, including Knox on the mobile backend.
    with transaction.atomic():
        item = get_object_or_404(Item.objects.select_for_update(), pk=item_id)
        if item.owner_id == request.user.pk:
            raise ValidationError({"detail": "You cannot make an offer on your own item."})
        if item.owner_id is None or item.source != "user":
            raise ValidationError({"detail": "This listing does not accept offers."})
        if item.status != Item.Status.AVAILABLE:
            return Response({"detail": "This item is no longer available."},
                            status=status.HTTP_409_CONFLICT)
        if request.method == "GET":
            choices = _own_available_items(request.user) if item.listing_type == Item.ListingType.SWAP else []
            return Response({"offered_items": [{"id": entry.pk, "title": entry.title} for entry in choices]})

        form = ItemRequestForm(request.data, item=item, user=request.user)
        if not form.is_valid():
            errors = form.errors.get_json_data()
            raise ValidationError({field: [entry["message"] for entry in entries]
                                   for field, entries in errors.items()})
        offer = form.save()
        # Use the field contract already consumed by MatchingApi.createRequest.
        return Response({
            "id": offer.pk,
            "item": item.pk,
            "item_title": item.title,
            "owner_username": item.owner.username,
            "requester": offer.requester_id,
            "requester_username": request.user.username,
            "offered_item": offer.offered_item_id,
            "offer_price": str(offer.offer_price) if offer.offer_price is not None else None,
            "message": offer.message,
            "status": offer.status,
            "created_at": offer.created_at,
            "updated_at": offer.updated_at,
        }, status=status.HTTP_201_CREATED)


class MatchingConflict(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = "This action is not allowed right now."


def _raise_form_errors(form):
    errors = {("non_field_errors" if name == "__all__" else name): list(messages)
              for name, messages in form.errors.items()}
    raise ValidationError(errors)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def dashboard(request):
    """?tab=incoming|sent|offers_received|offers_sent (default incoming)."""
    tab = request.query_params.get("tab", "incoming")
    if tab not in TAB_KEYS:
        raise ValidationError({"tab": f"Use one of: {', '.join(TAB_KEYS)}."})
    user = request.user
    requests_qs = ItemRequest.objects.select_related("item", "item__owner", "requester")
    offers_qs = ItemOffer.objects.select_related(
        "item", "wanted_post", "wanted_post__requester", "offerer")
    context = {"request": request}
    if tab == "incoming":
        data = ItemRequestSerializer(requests_qs.filter(item__owner=user), many=True, context=context)
    elif tab == "sent":
        data = ItemRequestSerializer(requests_qs.filter(requester=user), many=True, context=context)
    elif tab == "offers_received":
        data = ItemOfferSerializer(offers_qs.filter(wanted_post__requester=user), many=True, context=context)
    else:
        data = ItemOfferSerializer(offers_qs.filter(offerer=user), many=True, context=context)
    return Response({"tab": tab, "results": data.data})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def offer_create(request, wanted_id):
    post = get_object_or_404(WantedPost.objects.select_related("requester"), pk=wanted_id)
    if post.requester_id == request.user.pk:
        raise ValidationError({"detail": "Cannot offer on your own post."})
    if post.status != WantedPost.Status.OPEN:
        raise MatchingConflict("This wanted post is no longer accepting offers.")
    form = ItemOfferForm(request.data, wanted_post=post, user=request.user)
    if not form.is_valid():
        _raise_form_errors(form)
    obj = form.save()
    return Response(ItemOfferSerializer(obj, context={"request": request}).data,
                    status=status.HTTP_201_CREATED)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def wanted_suggestions(request, pk):
    post = get_object_or_404(WantedPost.objects.select_related("requester"), pk=pk)
    if post.requester_id != request.user.pk:
        raise PermissionDenied("Only the wanted post owner can view these suggestions.")
    return Response(MatchSerializer(suggest_items_for_wanted(post), many=True).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def item_suggestions(request, item_id):
    item = get_object_or_404(Item, pk=item_id)
    if item.owner_id != request.user.pk:
        raise PermissionDenied("Only the item owner can view these suggestions.")
    return Response(MatchSerializer(suggest_wanted_for_item(item), many=True).data)


def _transition(request, model, serializer_class, func, pk):
    get_object_or_404(model, pk=pk)
    try:
        obj = func(pk, request.user)
    except MatchingError as error:
        raise MatchingConflict(str(error)) from error
    return Response(serializer_class(obj, context={"request": request}).data)


def _action(model, serializer_class, func):
    @api_view(["POST"])
    @permission_classes([IsAuthenticated])
    def view(request, pk):
        return _transition(request, model, serializer_class, func, pk)
    view.__name__ = func.__name__
    return view


request_accept = _action(ItemRequest, ItemRequestSerializer, services.accept_request)
request_reject = _action(ItemRequest, ItemRequestSerializer, services.reject_request)
request_cancel = _action(ItemRequest, ItemRequestSerializer, services.cancel_request)
offer_accept = _action(ItemOffer, ItemOfferSerializer, services.accept_offer)
offer_reject = _action(ItemOffer, ItemOfferSerializer, services.reject_offer)
offer_withdraw = _action(ItemOffer, ItemOfferSerializer, services.withdraw_offer)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def home_suggestions(request):
    user = request.user
    items = Item.objects.filter(status=Item.Status.AVAILABLE, source="user").select_related("owner")
    posts = WantedPost.objects.filter(status=WantedPost.Status.OPEN)
    own_items = [item for item in items.filter(owner=user).order_by("-pk")[:20]
                 if not item.is_catalog]
    own_posts = list(posts.filter(requester=user).order_by("-created_at")[:20])
    pairs = []
    if own_items:
        other_posts = list(posts.exclude(requester=user).order_by("-created_at")[:100])
        pairs.extend((item, post, "wanted") for item in own_items for post in other_posts)
    if own_posts:
        other_items = [item for item in items.filter(owner__isnull=False).exclude(owner=user).order_by("-pk")[:100]
                       if not item.is_catalog]
        pairs.extend((item, post, "item") for post in own_posts for item in other_items)
    matches = [(match, kind) for item, post, kind in pairs if (match := evaluate(item, post))]
    matches.sort(key=lambda entry: (-entry[0].score, -entry[0].item.pk, entry[0].wanted_post.pk))
    return Response([
        {**MatchSerializer(match).data, "kind": kind}
        for match, kind in matches[:10]
    ])




@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_photo_offer_create(request, wanted_id):
    """Token-authenticated mobile wrapper for the existing photo-offer flow."""
    from .views import photo_offer_create

    django_request = request._request
    django_request.user = request.user
    django_request.META["HTTP_X_OFFER_USER"] = str(request.user.pk)
    django_request._post = request.data
    django_request._files = request.FILES
    return photo_offer_create(django_request, wanted_id)
