from drf_spectacular.utils import extend_schema
from rest_framework import generics, permissions, status
from rest_framework.response import Response

from common.serializers import EmptySerializer
from common.views import RefusalMixin, SelectedGameMixin
from member.serializers import MemberSerializer

from .models import Bot


class GameBotCreateView(RefusalMixin, SelectedGameMixin, generics.GenericAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = MemberSerializer

    @extend_schema(request=EmptySerializer, responses={201: MemberSerializer})
    def post(self, request, *args, **kwargs):
        member = Bot.objects.add_to_game(self.get_game(), request.user)
        return Response(
            self.get_serializer(member).data, status=status.HTTP_201_CREATED
        )
