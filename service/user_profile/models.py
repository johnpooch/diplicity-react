import hashlib

from django.contrib.auth.models import User
from django.db import models, transaction
from django.db.models.expressions import RawSQL
from django.urls import reverse
from django.utils.functional import cached_property

from common.constants import UserKind
from common.models import BaseModel
from member.models import Member, commitment_points

PUBLIC_CODE_ALPHABET = "23456789BCDFGHJKMNPQRSTVWXZ"
PUBLIC_CODE_LENGTH = 6
RANDOM_PUBLIC_CODE = RawSQL(
    " || ".join(
        [
            f"substr('{PUBLIC_CODE_ALPHABET}', "
            f"1 + floor(random() * {len(PUBLIC_CODE_ALPHABET)})::int, 1)"
        ]
        * PUBLIC_CODE_LENGTH
    ),
    (),
)


class UserProfileQuerySet(models.QuerySet):
    def with_related_data(self):
        return self.select_related("user__bot", "uploaded_picture")

    def addable_to_game(self, game):
        return (
            self.filter(user__bot__isnull=False)
            .select_related("user", "uploaded_picture")
            .exclude(user__members__game=game)
            .order_by("name")
        )

    def with_commitment_total(self):
        return self.annotate(
            commitment_total=commitment_points(
                "user__members__commitment_entries__kind"
            )
        )


class UserProfileManager(models.Manager):
    def get_queryset(self):
        return UserProfileQuerySet(self.model, using=self._db)

    def with_related_data(self):
        return self.get_queryset().with_related_data()

    def addable_to_game(self, game):
        return self.get_queryset().addable_to_game(game)

    def with_commitment_total(self):
        return self.get_queryset().with_commitment_total()


class UserProfile(BaseModel):
    objects = UserProfileManager()
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    name = models.CharField(max_length=255)
    picture = models.URLField(null=True, blank=True)
    kind = models.CharField(
        max_length=20,
        choices=UserKind.KIND_CHOICES,
        default=UserKind.HUMAN,
    )
    is_moderator = models.BooleanField(default=False, db_default=False)
    public_code = models.CharField(
        max_length=PUBLIC_CODE_LENGTH,
        unique=True,
        editable=False,
        db_default=RANDOM_PUBLIC_CODE,
    )

    @property
    def is_bot(self):
        return hasattr(self.user, "bot")

    @cached_property
    def commitment_total(self):
        return Member.objects.commitment_totals([self.user_id]).get(self.user_id, 0)

    @property
    def has_uploaded_picture(self) -> bool:
        return UserProfilePicture.objects.filter(profile=self).exists()

    def picture_url(self, request=None) -> str | None:
        try:
            picture = self.uploaded_picture
        except UserProfilePicture.DoesNotExist:
            return self.picture
        path = reverse(
            "user-picture-image",
            kwargs={"user_id": self.user_id, "content_hash": picture.content_hash},
        )
        return request.build_absolute_uri(path) if request else path


class UserProfilePictureManager(models.Manager):
    def store(self, profile, data, content_type):
        with transaction.atomic():
            self.filter(profile=profile).delete()
            picture = self.create(
                profile=profile,
                content_type=content_type,
                content_hash=hashlib.sha256(data).hexdigest(),
            )
            UserProfilePictureContent.objects.create(picture=picture, data=data)
        return picture


class UserProfilePicture(BaseModel):
    objects = UserProfilePictureManager()
    profile = models.OneToOneField(
        UserProfile, on_delete=models.CASCADE, related_name="uploaded_picture"
    )
    content_type = models.CharField(max_length=20)
    content_hash = models.CharField(max_length=64, editable=False)

    def __str__(self):
        return f"{self.profile.name} picture"


class UserProfilePictureContent(BaseModel):
    picture = models.OneToOneField(
        UserProfilePicture, on_delete=models.CASCADE, related_name="content"
    )
    data = models.BinaryField()

    def __str__(self):
        return f"{self.picture} content"
