import json

from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.http import QueryDict
from rest_framework import serializers, status
from knox.auth import TokenAuthentication
from knox.models import AuthToken
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Profile
from .review_data import received_reviews, review_summary
from items.models import Item
from items.serializers import ItemSerializer


User = get_user_model()


class MobileRegisterSerializer(serializers.Serializer):
    username = serializers.CharField(
        max_length=User._meta.get_field("username").max_length,
        validators=User._meta.get_field("username").validators,
    )
    password1 = serializers.CharField(write_only=True, min_length=8, trim_whitespace=False)
    password2 = serializers.CharField(write_only=True, min_length=8, trim_whitespace=False)

    def validate_username(self, value):
        username = value.strip()
        if User.objects.filter(username__iexact=username).exists():
            raise serializers.ValidationError("A user with that username already exists.")
        return username

    def validate(self, attrs):
        if attrs["password1"] != attrs["password2"]:
            raise serializers.ValidationError({"password2": ["The two password fields didn’t match."]})
        candidate = User(username=attrs["username"])
        try:
            validate_password(attrs["password1"], user=candidate)
        except DjangoValidationError as error:
            raise serializers.ValidationError({"password1": list(error.messages)})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        user = User.objects.create_user(
            username=validated_data["username"],
            password=validated_data["password1"],
        )
        Profile.objects.get_or_create(user=user)
        return user


class MobileLoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=User._meta.get_field("username").max_length)
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class MobileProfileUpdateSerializer(serializers.Serializer):
    username = serializers.CharField(
        max_length=User._meta.get_field("username").max_length,
        required=False,
        validators=User._meta.get_field("username").validators,
    )
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone_number = serializers.CharField(max_length=30, required=False, allow_blank=True)
    date_of_birth = serializers.DateField(required=False, allow_null=True)
    gender = serializers.ChoiceField(choices=Profile.GENDER_CHOICES, required=False, allow_blank=True)

    def validate_username(self, value):
        username = value.strip()
        if User.objects.filter(username__iexact=username).exclude(pk=self.context["request"].user.pk).exists():
            raise serializers.ValidationError("A user with that username already exists.")
        return username

    def validate_email(self, value):
        email = value.strip()
        if email and User.objects.filter(email__iexact=email).exclude(pk=self.context["request"].user.pk).exists():
            raise serializers.ValidationError("Email ini sudah digunakan, silahkan memakai email lain")
        return email


class MobileRegisterView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_scope = "auth_register"

    def post(self, request):
        serializer = MobileRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        _, token = AuthToken.objects.create(user=user)
        return Response({"token": token, "user": user_payload(user)}, status=status.HTTP_201_CREATED)


class MobileLoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_scope = "auth_login"

    def post(self, request):
        serializer = MobileLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            request=request._request,
            username=serializer.validated_data["username"].strip(),
            password=serializer.validated_data["password"],
        )
        if user is None:
            return Response({"detail": "Username atau password salah."}, status=status.HTTP_400_BAD_REQUEST)
        _, token = AuthToken.objects.create(user=user)
        return Response({
            "success": True,
            "message": "Login berhasil.",
            "token": token,
            "user": user_payload(user),
        })


class MobileLogoutView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        request.auth.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MobileProfileView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile, _ = Profile.objects.get_or_create(user=request.user)
        return Response(profile_payload(request, profile))

    def patch(self, request):
        serializer = MobileProfileUpdateSerializer(data=request.data, partial=True,
                                                   context={"request": request})
        serializer.is_valid(raise_exception=True)
        profile, _ = Profile.objects.get_or_create(user=request.user)
        data = serializer.validated_data
        if "username" in data:
            request.user.username = data["username"]
        if "first_name" in data:
            request.user.first_name = data["first_name"].strip()
        if "email" in data:
            request.user.email = data["email"]
        user_fields = [field for field in ("username", "first_name", "email") if field in data]
        if user_fields:
            request.user.save(update_fields=user_fields)
        for field in ("phone_number", "date_of_birth", "gender"):
            if field in data:
                setattr(profile, field, data[field])
        profile.save()
        return Response(profile_payload(request, profile))


class MobileProfileItemsView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        items = Item.objects.filter(owner=request.user, source="user").prefetch_related("images")
        return Response({"results": ItemSerializer(items, many=True).data})


class MobileProfileFavoritesView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        items = Item.objects.filter(liked_by=request.user).prefetch_related("images")
        return Response({"results": ItemSerializer(items, many=True).data})


class MobileProfileReviewsView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        stats = review_summary(request.user)
        score = stats["review_score"]
        return Response({
            "review_score": float(score) if score is not None else None,
            "review_count": stats["review_count"],
            "reviews": [
                {
                    "reviewer": review.reviewer.username,
                    "rating": review.rating,
                    "comment": review.comment,
                    "created_at": review.created_at.isoformat(),
                }
                for review in received_reviews(request.user)
            ],
        })


class MobileAccountEndpoint(APIView):
    """Expose the existing account JSON handlers to token-authenticated clients."""

    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, FormParser, MultiPartParser]
    endpoint = None

    def _call(self, request, **kwargs):
        # TokenAuthentication has run before the handler method is called.
        django_request = request._request
        django_request.user = request.user
        django_request.auth = request.auth
        if django_request.content_type == "application/json":
            django_request._body = json.dumps(request.data).encode("utf-8")
        else:
            django_request._post = QueryDict("", mutable=True)
            django_request._post.update(request.data)
            django_request._files = request.FILES
        return self.endpoint(django_request, **kwargs)

    def get(self, request, **kwargs):
        return self._call(request, **kwargs)

    def post(self, request, **kwargs):
        return self._call(request, **kwargs)

    def patch(self, request, **kwargs):
        return self._call(request, **kwargs)

    def delete(self, request, **kwargs):
        return self._call(request, **kwargs)


def mobile_endpoint(endpoint):
    return type(f"Mobile{endpoint.__name__}", (MobileAccountEndpoint,), {"endpoint": staticmethod(endpoint)}).as_view()


def user_payload(user):
    return {
        "id": user.pk,
        "username": user.username,
        "first_name": user.first_name,
        "email": user.email,
    }


def profile_payload(request, profile):
    photo_url = None
    if profile.photo:
        try:
            photo_url = request.build_absolute_uri(profile.photo.url)
        except ValueError:
            photo_url = None
    return {
        **user_payload(request.user),
        "name": request.user.first_name or request.user.username,
        "photo": photo_url,
        "date_of_birth": profile.date_of_birth.isoformat() if profile.date_of_birth else None,
        "gender": profile.gender,
        "phone_number": profile.phone_number,
    }
