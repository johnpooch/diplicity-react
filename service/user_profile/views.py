from rest_framework import permissions, generics
from rest_framework.parsers import MultiPartParser
from django.db import transaction
from django.db.models import F, Q
from django.http import HttpResponse, HttpResponseNotFound
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views import View
from drf_spectacular.utils import extend_schema

from game.models import Game
from member.models import Member
from phase.models import PhaseState
from common.constants import GameStatus, PhaseStatus
from common.pagination import StandardPageNumberPagination
from common.permissions import CanUseBotOpponent, IsGameManager, IsPendingGame
from common.views import IMAGE_CONTENT_SECURITY_POLICY, SelectedGameMixin
from .models import UserProfile, UserProfilePicture, UserProfilePictureContent
from .serializers import (
    AddableUserSerializer,
    PublicUserGameSerializer,
    PublicUserProfileSerializer,
    UserProfilePictureSerializer,
    UserProfileSerializer,
)


class UserProfileRetrieveView(generics.RetrieveAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = UserProfileSerializer

    def get_object(self):
        return UserProfile.objects.with_related_data().get(user=self.request.user)


class UserProfileUpdateView(generics.UpdateAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = UserProfileSerializer

    def get_object(self):
        return UserProfile.objects.with_related_data().get(user=self.request.user)


@extend_schema(
    request={"multipart/form-data": UserProfilePictureSerializer},
    responses={200: UserProfileSerializer},
    methods=["PUT"],
)
class UserProfilePictureView(generics.UpdateAPIView, generics.DestroyAPIView):
    """Upload or remove the signed-in user's profile picture."""

    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser]
    serializer_class = UserProfilePictureSerializer
    http_method_names = ["put", "delete", "options"]

    def get_object(self):
        return UserProfile.objects.with_related_data().get(user=self.request.user)

    def perform_destroy(self, instance):
        UserProfilePicture.objects.filter(profile=instance).delete()


class UserProfilePictureImageView(View):
    def get(self, request, user_id, content_hash):
        try:
            content = UserProfilePictureContent.objects.select_related("picture").get(
                picture__profile__user_id=user_id, picture__content_hash=content_hash
            )
        except UserProfilePictureContent.DoesNotExist:
            return HttpResponseNotFound()

        response = HttpResponse(content.data, content_type=content.picture.content_type)
        response["Cache-Control"] = "public, max-age=31536000, immutable"
        response["Content-Security-Policy"] = IMAGE_CONTENT_SECURITY_POLICY
        return response


class PublicUserProfileRetrieveView(generics.RetrieveAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = PublicUserProfileSerializer

    def get_object(self):
        user_id = self.kwargs["user_id"]
        return get_object_or_404(
            UserProfile.objects.with_related_data().with_commitment_total(),
            user_id=user_id,
        )


class PublicUserGameListView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = PublicUserGameSerializer
    pagination_class = StandardPageNumberPagination

    def get_queryset(self):
        return (
            Member.objects.players()
            .filter(
                Q(removed_at__isnull=True, replaced_by__isnull=True)
                | Q(withdrawn_at__isnull=False),
                user_id=self.kwargs["user_id"],
                game__status=GameStatus.COMPLETED,
                game__sandbox=False,
                game__anonymous=False,
            )
            .select_related("game__variant", "game__victory", "nation", "rating_result")
            .prefetch_related("game__victory__members")
            .order_by(
                F("game__finished_at").desc(nulls_last=True),
                "-game__created_at",
                "-game_id",
            )
        )


class AddableUserListView(SelectedGameMixin, generics.ListAPIView):
    permission_classes = [
        permissions.IsAuthenticated,
        IsPendingGame,
        IsGameManager,
        CanUseBotOpponent,
    ]
    serializer_class = AddableUserSerializer

    def get_queryset(self):
        return UserProfile.objects.addable_to_game(self.get_game())


class UserAccountDeleteView(generics.DestroyAPIView):
    permission_classes = [permissions.IsAuthenticated]

    def get_object(self):
        return self.request.user

    def perform_destroy(self, instance):
        with transaction.atomic():
            user_members = Member.objects.filter(user=instance)
            unstarted_statuses = [GameStatus.PENDING, GameStatus.MUSTERING]
            pending_game_ids = list(
                user_members.filter(game__status__in=unstarted_statuses).values_list(
                    "game_id", flat=True
                )
            )
            user_members.filter(game__status__in=unstarted_statuses).delete()
            ongoing_members = user_members.filter(
                game__status__in=[GameStatus.ACTIVE, GameStatus.COMPLETED]
            )
            ongoing_members.holding_seat().update(removed_at=timezone.now())
            PhaseState.objects.filter(
                member__in=ongoing_members, phase__status=PhaseStatus.ACTIVE
            ).update(has_possible_orders=False)
            for game in Game.objects.filter(id__in=pending_game_ids):
                game.return_to_pending()
                game.delete_if_empty_pending()
            instance.delete()
