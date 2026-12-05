from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.urls import reverse
from django.utils.translation import gettext as _
from .models import Review
from .forms import ReviewForm


def _public_breadcrumbs(current_title):
    """Хлебные крошки для публичных страниц отзывов."""
    return [
        {"title": _("Главная"), "url": reverse("app_home:home")},
        {"title": _("Отзывы"), "url": reverse("app_reviews:review_list")},
        {"title": current_title, "url": "#"},
    ]


def review_list(request):
    """Отображает «Книгу замечаний и предложений»: публичный список опубликованных комментариев."""
    comments = Review.objects.filter(is_published=True, status="approved").select_related("user")
    return render(
        request,
        "app_reviews/book.html",
        {
            "comments": comments,
            "breadcrumbs": _public_breadcrumbs(_("Книга замечаний")),
        },
    )


def review_detail(request, pk):
    review = get_object_or_404(Review, pk=pk, is_published=True, status="approved")
    return render(
        request,
        "app_reviews/review_detail.html",
        {
            "review": review,
            "breadcrumbs": _public_breadcrumbs(_("Отзыв")),
        },
    )


@login_required
def add_review(request):
    if request.method == "POST":
        form = ReviewForm(request.POST)
        if form.is_valid():
            review = form.save(commit=False)
            review.user = request.user
            review.save()
            messages.success(request, "Ваш отзыв отправлен на модерацию! Мы его опубликуем, как только он пройдет проверку!")
            return redirect("app_reviews:review_list")
    else:
        form = ReviewForm()

    return render(
        request,
        "app_reviews/add_review.html",
        {
            "form": form,
            "breadcrumbs": _public_breadcrumbs(_("Оставить отзыв")),
        },
    )
