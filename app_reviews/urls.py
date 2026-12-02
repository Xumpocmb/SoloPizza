from django.urls import path
from app_reviews.views import add_review, review_detail, review_list

app_name = "app_reviews"

urlpatterns = [
    path("", review_list, name="review_list"),
    path("add/", add_review, name="add_review"),
    path("<int:pk>/", review_detail, name="review_detail"),
]
