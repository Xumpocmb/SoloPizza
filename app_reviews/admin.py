from django.contrib import admin
from django.utils import timezone

from .models import Review


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "short_text",
        "rating",
        "status",
        "is_published",
        "created_at",
        "moderator",
    )
    list_editable = ("status", "is_published")
    list_filter = ("status", "is_published", "rating", "created_at")
    search_fields = ("user__username", "user__email", "text", "moderation_comment")
    date_hierarchy = "created_at"
    list_per_page = 25
    readonly_fields = ("moderator", "moderation_date", "created_at", "updated_at")
    actions = ("approve_reviews", "reject_reviews")
    fieldsets = (
        ("Отзыв", {
            "fields": ("user", "rating", "text"),
        }),
        ("Публикация", {
            "fields": ("status", "is_published", "moderation_comment"),
        }),
        ("Служебное", {
            "fields": ("moderator", "moderation_date", "created_at", "updated_at"),
            "classes": ("collapse",),
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("user", "moderator")

    @admin.display(description="Текст отзыва")
    def short_text(self, obj):
        return obj.text[:80] + ("…" if len(obj.text) > 80 else "")

    @admin.action(description="Одобрить выбранные отзывы")
    def approve_reviews(self, request, queryset):
        self._moderate(request, queryset, "approved")

    @admin.action(description="Отклонить выбранные отзывы")
    def reject_reviews(self, request, queryset):
        self._moderate(request, queryset, "rejected")

    def _moderate(self, request, queryset, status):
        now = timezone.now()
        updated = 0
        for review in queryset:
            review.status = status
            review.moderator = request.user
            review.moderation_date = now
            review.save(update_fields=["status", "moderator", "moderation_date", "updated_at"])
            updated += 1
        self.message_user(request, f"Отзывов обработано: {updated}.")

    def save_model(self, request, obj, form, change):
        if "status" in form.changed_data:
            obj.moderator = request.user
            obj.moderation_date = timezone.now()
        super().save_model(request, obj, form, change)
