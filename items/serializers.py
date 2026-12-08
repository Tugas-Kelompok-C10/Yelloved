from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from .forms import ItemForm
from .models import Item, ItemImage


class ItemSerializer(serializers.ModelSerializer):
    price_display = serializers.CharField(read_only=True)
    image_url = serializers.CharField(source='display_image_url', read_only=True)
    detail_url = serializers.CharField(source='get_absolute_url', read_only=True)

    class Meta:
        model = Item
        fields = (
            'id', 'title', 'description', 'category', 'condition', 'listing_type',
            'price_display', 'location', 'image_url', 'status', 'detail_url',
        )
        read_only_fields = fields


class ItemDetailSerializer(ItemSerializer):
    seller_id = serializers.IntegerField(source='owner_id', read_only=True)
    accepts_offers = serializers.SerializerMethodField()

    class Meta(ItemSerializer.Meta):
        fields = ItemSerializer.Meta.fields + ('seller_id', 'accepts_offers')

    def get_accepts_offers(self, item):
        return (item.owner_id is not None and item.source == 'user'
                and item.status == Item.Status.AVAILABLE)


class ItemWriteSerializer(serializers.ModelSerializer):
    images = serializers.ListField(child=serializers.FileField(), required=False, write_only=True)

    class Meta:
        model = Item
        fields = (
            'title', 'description', 'category', 'condition', 'listing_type', 'price',
            'location', 'image_url', 'images', 'status',
        )

    def get_fields(self):
        fields = super().get_fields()
        if self.instance is None:
            fields.pop('status')
        return fields

    def validate_images(self, uploads):
        try:
            return ItemForm.base_fields['images'].clean(uploads)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from error

    def validate(self, attrs):
        existing = self.instance if self.instance is not None else Item()
        price = attrs.get('price', existing.price)
        item = Item(
            listing_type=attrs.get('listing_type', existing.listing_type),
            price=price,
        )
        try:
            item.clean()
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.message_dict) from error
        if item.price != price:
            attrs['price'] = item.price
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        images = validated_data.pop('images', [])
        item = super().create(validated_data)
        if images:
            self._save_images(item, images)
        return item

    def update(self, instance, validated_data):
        images = validated_data.pop('images', None)
        item = super().update(instance, validated_data)
        # An omitted gallery keeps the current photos. An explicit list replaces it.
        if images is not None:
            item.images.all().delete()
            self._save_images(item, images)
        return item

    def _save_images(self, item, uploads):
        images = [ItemImage.objects.create(item=item, image=upload, order=order)
                  for order, upload in enumerate(uploads)]
        item.image = images[0].image.name if images else ''
        item.save(update_fields=['image'])
