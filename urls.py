from django.urls import path
from app import views

urlpatterns = [
    path("",                views.index,          name="index"),
    path("diagnose/",       views.diagnose,       name="diagnose"),       # SSE 流
    path("knowledge/",      views.knowledge_view, name="knowledge_view"), # 编辑知识库
    path("knowledge/save/", views.knowledge_save, name="knowledge_save"), # 保存知识库
]
