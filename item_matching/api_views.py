from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from .views import photo_offer_create


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def mobile_photo_offer_create(request, wanted_id):
    """Token-authenticated mobile wrapper for the existing photo-offer flow."""
    django_request = request._request
    django_request.user = request.user
    django_request.META["HTTP_X_OFFER_USER"] = str(request.user.pk)
    django_request._post = request.data
    django_request._files = request.FILES
    return photo_offer_create(django_request, wanted_id)
