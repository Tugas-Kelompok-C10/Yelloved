from django.db import transaction
from django.shortcuts import get_object_or_404
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.mixins import ListModelMixin, RetrieveModelMixin
from rest_framework.permissions import SAFE_METHODS, IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from .forms import ItemFilterForm
from .models import Item
from .serializers import ItemDetailSerializer, ItemSerializer, ItemWriteSerializer


class ItemOwnerOrReadOnly(IsAuthenticatedOrReadOnly):
    message = 'Hanya pemilik yang dapat mengelola item ini. Barang katalog demo dilindungi.'

    def has_object_permission(self, request, view, obj):
        return request.method in SAFE_METHODS or (
            obj.owner_id == request.user.pk and obj.source == 'user' and not obj.is_catalog
        )


class ItemAPIView(GenericAPIView):
    serializer_class = ItemSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]
    renderer_classes = [JSONRenderer]

    def get_authenticators(self):
        # Preserve public catalogue reads even for clients with a stale token.
        if self.request.method in SAFE_METHODS:
            return []
        return super().get_authenticators()

    def get_serializer_class(self):
        if self.request.method in ('POST', 'PATCH'):
            return ItemWriteSerializer
        return super().get_serializer_class()


class ItemListView(ListModelMixin, ItemAPIView):
    def get_queryset(self):
        choice_filters = ('category', 'condition', 'listing_type')
        params = self.request.query_params
        form = ItemFilterForm({name: params.get(name, '') for name in ('q', *choice_filters)})
        if not form.is_valid():
            raise ValidationError(form.errors)

        data = form.cleaned_data
        queryset = Item.objects.filter(status=Item.Status.AVAILABLE).prefetch_related('images')
        if data['q']:
            queryset = queryset.filter(Q(title__icontains=data['q']) | Q(description__icontains=data['q']))
        return queryset.filter(**{name: data[name] for name in choice_filters if data[name]})

    def get(self, request, *args, **kwargs):
        return self.list(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = serializer.save(owner=request.user)
        return Response(ItemSerializer(item).data, status=status.HTTP_201_CREATED)


class ItemDetailView(RetrieveModelMixin, ItemAPIView):
    serializer_class = ItemDetailSerializer
    permission_classes = [ItemOwnerOrReadOnly]

    def get_queryset(self):
        if self.request.method in SAFE_METHODS:
            return Item.objects.filter(status=Item.Status.AVAILABLE)
        return Item.objects.select_for_update()

    def get(self, request, *args, **kwargs):
        return self.retrieve(request, *args, **kwargs)

    @transaction.atomic
    def patch(self, request, *args, **kwargs):
        serializer = self.get_serializer(self.get_object(), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        item = serializer.save()
        return Response(ItemDetailSerializer(item).data)

    def delete(self, request, *args, **kwargs):
        try:
            with transaction.atomic():
                self.get_object().delete()
        except ProtectedError:
            return Response({'detail': 'Item terkait transaksi dan tidak dapat dihapus.'},
                            status=status.HTTP_409_CONFLICT)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ItemFavoriteView(GenericAPIView):
    permission_classes = [IsAuthenticated]
    renderer_classes = [JSONRenderer]

    def get(self, request, pk):
        item = get_object_or_404(Item, pk=pk)
        return Response({'is_favorited': item.liked_by.filter(pk=request.user.pk).exists()})

    def put(self, request, pk):
        favorite = request.data.get('is_favorited')
        if not isinstance(favorite, bool):
            raise ValidationError({'is_favorited': 'Expected a boolean.'})
        item = get_object_or_404(Item, pk=pk)
        if favorite:
            item.liked_by.add(request.user)
        else:
            item.liked_by.remove(request.user)
        return Response({'is_favorited': favorite})
