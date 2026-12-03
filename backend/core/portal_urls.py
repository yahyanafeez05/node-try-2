from django.urls import path

from core import portal_api as p

urlpatterns = [
    path('state/', p.api(GET=p.get_state)),
    path('teachers/', p.api(GET=p.get_teachers)),
    path('students/', p.api('teacher', GET=p.get_students)),
    path('students/<int:pk>/', p.api('teacher', GET=p.get_student_detail)),
    path('students/profile/<str:email>/', p.api('teacher', GET=p.get_student_detail_by_email)),
    path('teacher/activity/', p.api('teacher', GET=p.get_teacher_activity)),
    path('teacher/activity/close/', p.api('teacher', POST=p.read_notifications)),
    path('teacher/activity/mark-all-read/', p.api('teacher', POST=p.read_notifications)),
    path('profile/', p.api(POST=p.update_profile, DELETE=p.delete_profile)),
    path('notifications/read/', p.api(POST=p.read_notifications)),

    path('projects/', p.api('student', POST=p.create_project)),
    path('projects/<int:pk>/', p.api('student', PATCH=p.edit_project, DELETE=p.delete_project)),
    path('projects/<int:pk>/edit/', p.api('student', POST=p.edit_project)),
    path('projects/<int:pk>/delete/', p.api('student', POST=p.delete_project)),
    path('projects/<int:pk>/progress/', p.api('student', POST=p.set_progress)),
    path('projects/<int:pk>/file/', p.api('student', POST=p.attach_file, DELETE=p.remove_file)),
    path('projects/<int:pk>/file/delete/', p.api('student', POST=p.remove_file)),
    path('projects/<int:pk>/share/', p.api('student', POST=p.share_project)),
    path('projects/<int:pk>/review/', p.api('teacher', POST=p.review_project)),

    path('topics/select/', p.api('student', POST=p.select_topic)),
    path('topics/upload/', p.api('teacher', POST=p.upload_topics)),

    path('teams/', p.api('student', POST=p.create_team)),
    path('teams/<int:pk>/', p.api('student', POST=p.edit_team, DELETE=p.delete_team)),
    path('teams/<int:pk>/invite/', p.api('student', POST=p.invite)),
    path('teams/<int:pk>/respond/', p.api('student', POST=p.respond_invite)),

    path('queries/', p.api('student', POST=p.ask)),
    path('queries/<int:pk>/', p.api('student', PATCH=p.edit_query, DELETE=p.delete_query)),
    path('queries/<int:pk>/answer/', p.api('teacher', POST=p.answer)),

    path('chat/unread/', p.api(GET=p.chat_unread)),
    path('chat/team/<int:pk>/', p.api('student', GET=p.team_chat, POST=p.send_team_chat)),
    path('chat/team/<int:pk>/read/', p.api('student', POST=p.mark_team_read)),
    path('chat/direct/<int:pk>/', p.api('student', GET=p.direct_chat, POST=p.send_direct_chat)),
    path('chat/direct/<int:pk>/read/', p.api('student', POST=p.mark_direct_read)),

    path('media/<slug:kind>/<int:pk>/', p.api(GET=p.media)),
]
