from django.urls import path
from app import views

urlpatterns = [
    path("",          views.index,    name="index"),
    path("diagnose/", views.diagnose, name="diagnose"),  # SSE 流
]
