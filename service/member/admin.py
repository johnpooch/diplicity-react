from django.contrib import admin

from .models import Member


@admin.register(Member)
class MemberAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "game",
        "kind",
        "nation_name",
        "eliminated_at",
        "civil_disorder_at",
        "removed_at",
        "withdrawn_at",
        "withdrawal_reason",
    )
    list_filter = (
        "kind",
        "eliminated_at",
        "civil_disorder_at",
        "removed_at",
        "withdrawn_at",
        "withdrawal_reason",
    )
    search_fields = ("user__username", "game__name")
    raw_id_fields = ("user", "game", "nation")

    def nation_name(self, obj):
        return obj.nation.name if obj.nation else "-"
