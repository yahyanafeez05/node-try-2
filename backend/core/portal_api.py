"""
Portal API (/api/portal/...): the endpoints used by the IDEA Portal web frontend.

Every endpoint needs a valid `Authorization: Bearer <token>` (issued by
/api/auth/login/ or /api/auth/register/) and checks role and ownership.
Mutations answer {"success": true, "state": {...}} with the caller's refreshed
workspace, so the UI never works from stale data.
"""
import csv
import io
import json
import mimetypes

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q, Count
from django.http import FileResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from core.models import (
    AccountType, AuthToken, InvitationStatus, Message, NotificationType,
    Project, ProjectFile, ProjectStatus, Query, QueryStatus, Team,
    TeamInvitation, TeamMember, TeamMessage, Topic, TopicStatus, User,
)
from core.views import (
    create_notification, mark_direct_messages_as_read,
    mark_team_messages_as_read, update_direct_message_unread_notifications,
    update_team_unread_notifications,
)

MAX_FILE = 25 * 1024 * 1024
MAX_AVATAR = 1024 * 1024
MAX_PHOTO = 5 * 1024 * 1024
IMAGE_TYPES = {'image/jpeg', 'image/png', 'image/webp', 'image/gif'}
POSTS = ('Administrator', 'Instructor')
DEPARTMENTS = ('CSE', 'AI & DS', 'CYBER SECURITY', 'MECHANICAL', 'ECE', 'EEE',
               'IT', 'EIE', 'MDE', 'AGRICULTURE', 'CIVIL')
SECTIONS = ('1', '2', '3')
PROGRESS = {'not_started': 0, 'in_progress': 50, 'completed': 100}
REVIEW = {
    'Approved': ProjectStatus.APPROVED,
    'In review': ProjectStatus.AWAITING_REVIEW,
    'Needs changes': ProjectStatus.REJECTED,
}


# ---------------------------------------------------------------- plumbing

class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message, self.status = message, status


def _token_user(request):
    # Only a bearer token counts here: never sessions, X-User-Email or ?user_id=.
    parts = request.headers.get('Authorization', '').split()
    if len(parts) != 2 or parts[0].lower() not in ('bearer', 'token'):
        return None
    token = AuthToken.objects.select_related('user').filter(key=parts[1], is_active=True).first()
    return token.user if token and token.user.is_active else None


def _is_teacher(user):
    return user.is_staff or user.account_type in (AccountType.TEACHER, AccountType.FACULTY)


def _role(user):
    return 'teacher' if _is_teacher(user) else 'student'


def api(role=None, **methods):
    """Build a view from {METHOD: handler}; handlers return None (= fresh state), a dict or a response."""
    @csrf_exempt
    def view(request, **kwargs):
        try:
            user = _token_user(request)
            if not user:
                raise ApiError('Please log in to continue.', 401)
            handler = methods.get(request.method)
            if not handler:
                raise ApiError('Method not allowed.', 405)
            if role and _role(user) != role:
                raise ApiError(f'Only {role} accounts can do this.', 403)
            data = request.POST.dict()
            if request.content_type == 'application/json' and request.body:
                try:
                    data = json.loads(request.body)
                except (ValueError, UnicodeDecodeError):
                    raise ApiError('The request body is not valid JSON.')
                if not isinstance(data, dict):
                    raise ApiError('The request body must be an object.')
            if request.method == 'GET':
                result = handler(request, user, data, **kwargs)
            else:
                with transaction.atomic():
                    result = handler(request, user, data, **kwargs)
            if isinstance(result, dict):
                if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and 'state' not in result:
                    if User.objects.filter(pk=user.pk).exists():
                        result['state'] = build_state(user)
                return JsonResponse({'success': True, **result})
            if result is not None:
                return result
            return JsonResponse({'success': True, 'state': build_state(user) if User.objects.filter(pk=user.pk).exists() else None})
        except ApiError as error:
            return JsonResponse({'success': False, 'message': error.message}, status=error.status)
    return view


def _text(data, key, limit, required=None):
    value = data.get(key)
    value = value.strip() if isinstance(value, str) else ''
    if required and not value:
        raise ApiError(required)
    if len(value) > limit:
        raise ApiError(f'{key.capitalize()} must be {limit:,} characters or fewer.')
    return value


def _progress(data):
    value = data.get('progress')
    if not isinstance(value, str) or value not in PROGRESS:
        raise ApiError('Choose a valid project progress.')
    return value


def _upload(request, key='file', required=False):
    file = request.FILES.get(key)
    if required and not file:
        raise ApiError('Choose a file to continue.')
    if file and file.size > MAX_FILE:
        raise ApiError('Files must be 25 MB or smaller.')
    return file


def _image(request, key, limit):
    file = request.FILES.get(key)
    if file and (file.content_type not in IMAGE_TYPES or file.size > limit):
        raise ApiError(f'Choose a JPEG, PNG, WebP or GIF image up to {limit // (1024 * 1024)} MB.')
    return file


def _discard(*fields):
    """Delete stored files once the surrounding transaction has committed."""
    for field in fields:
        if field and field.name:
            transaction.on_commit(lambda s=field.storage, n=field.name: s.delete(n))


# ---------------------------------------------------------------- lookups

def _owner(team):
    return team.leader or team.created_by


def _is_member(team, user):
    return _owner(team).id == user.id or team.memberships.filter(user=user).exists()


def _teams_of(user):
    return Team.objects.filter(
        Q(memberships__user=user) | Q(leader=user) | Q(leader__isnull=True, created_by=user)
    ).distinct()


def _team(pk, user, owner=False):
    team = None
    if str(pk).isdigit():
        team = Team.objects.select_related('leader', 'created_by').filter(pk=pk).first()
    if not team or not _is_member(team, user):
        raise ApiError('This team is no longer available.', 404)
    if owner and _owner(team).id != user.id:
        raise ApiError('Only the team leader can do this.', 403)
    return team


def _personal(pk, user):
    project = Project.objects.filter(pk=pk, owner=user, team__isnull=True).first()
    if not project:
        raise ApiError('This project could not be found.', 404)
    return project


def _latest_file(project):
    if hasattr(project, '_prefetched_objects_cache') and 'files' in project._prefetched_objects_cache:
        files = [f for f in project.files.all() if getattr(f, 'pk', None) is not None]
        return files[0] if files else None
    return ProjectFile.objects.filter(project=project).order_by('-uploaded_at').first()


def _students():
    return User.objects.filter(is_active=True, is_staff=False).exclude(
        account_type__in=(AccountType.TEACHER, AccountType.FACULTY))


def _teachers():
    return User.objects.filter(is_active=True).filter(
        Q(is_staff=True) | Q(account_type__in=(AccountType.TEACHER, AccountType.FACULTY)))


def _teacher_summary(u):
    return {
        'id': u.id,
        'name': u.full_name or u.email,
        'email': u.email,
        'post': getattr(u, 'post', '') or 'Instructor',
        'department': getattr(u, 'department', '') or '',
    }


def get_teachers(request, user, data):
    return {'teachers': [_teacher_summary(u) for u in _teachers()]}


def _notify_teachers(title, message, kind, tag='Activity', action_url=''):
    for teacher in _teachers():
        create_notification(teacher, title, message, kind, tag=tag, action_url=action_url)


# ---------------------------------------------------------------- serializers

def _iso(value):
    return value.isoformat() if value else None


def _time_ago(dt):
    if not dt:
        return 'Date not recorded'
    now = timezone.now()
    diff = now - dt
    seconds = int(diff.total_seconds())
    if seconds < 60:
        return 'Just now'
    if seconds < 3600:
        return f'{seconds // 60}m ago'
    if (now.date() - dt.date()).days == 0:
        return 'Today'
    if (now.date() - dt.date()).days == 1:
        return 'Yesterday'
    days = (now.date() - dt.date()).days
    if days < 7:
        return f'{days}d ago'
    return dt.strftime('%b %d')


def _account(user):
    data = {'id': user.id, 'name': user.full_name, 'email': user.email, 'role': _role(user),
            'department': user.department, 'section': user.section}
    if getattr(user, 'avatar', None) and user.avatar.name:
        data['avatar'] = f'/portal/media/avatar/{user.id}/?v={user.avatar.name}'
    if _is_teacher(user):
        data['post'] = user.post or POSTS[0]
    return data


def _project_status(project):
    if project.status == ProjectStatus.APPROVED:
        return 'Approved'
    if project.status == ProjectStatus.REJECTED:
        return 'Needs changes'
    if project.status in (ProjectStatus.AWAITING_REVIEW, ProjectStatus.SUBMITTED, ProjectStatus.COMPLETED):
        return 'In review'
    return 'Selected'


def _project_progress(project):
    file = _latest_file(project)
    if not file:
        if project.progress > 0 or project.status in (ProjectStatus.IN_PROGRESS, ProjectStatus.COMPLETED):
            Project.objects.filter(pk=project.pk).update(
                progress=PROGRESS['not_started'],
                status=ProjectStatus.NOT_STARTED if project.status in (ProjectStatus.IN_PROGRESS, ProjectStatus.COMPLETED) else project.status
            )
            project.progress = PROGRESS['not_started']
            if project.status in (ProjectStatus.IN_PROGRESS, ProjectStatus.COMPLETED):
                project.status = ProjectStatus.NOT_STARTED
        return 'not_started'
    else:
        if project.progress < PROGRESS['in_progress']:
            Project.objects.filter(pk=project.pk).update(
                progress=PROGRESS['in_progress'],
                status=ProjectStatus.IN_PROGRESS if project.status in (ProjectStatus.NOT_STARTED, ProjectStatus.DRAFT) else project.status
            )
            project.progress = PROGRESS['in_progress']
            if project.status in (ProjectStatus.NOT_STARTED, ProjectStatus.DRAFT):
                project.status = ProjectStatus.IN_PROGRESS
        if project.progress >= 100 or project.status == ProjectStatus.COMPLETED:
            return 'completed'
        return 'in_progress'


def _snapshot(project):
    return json.dumps([project.title, project.description,
                       project.attachment_version, _project_progress(project)])


def _project(project):
    file = _latest_file(project)
    selected = project.topic_id and not project.submitted_at
    when = (project.selected_at if selected else project.submitted_at) or project.created_at
    snapshot = _snapshot(project)
    return {
        'id': str(project.id),
        'name': project.title,
        'description': project.description,
        'type': f'Topic {project.topic.case_code}' if project.topic else 'Project submission',
        'topicCase': project.topic.case_code if project.topic else '',
        'dateLabel': 'Selected' if selected else 'Submitted',
        'submittedAt': _iso(when),
        'status': _project_status(project),
        'progress': _project_progress(project),
        'color': 'blue' if project.topic_id else 'orange',
        'fileName': file.filename if file else '',
        'remark': project.feedback,
        'submittedBy': project.owner.email,
        'sharedTeamIds': [str(copy.team_id) for copy in project.shared_copies.all()
                          if copy.team_id and copy.share_snapshot == snapshot],
    }


def _submission(project):
    owner = project.owner
    return {**_project(project), 'studentName': owner.full_name, 'studentEmail': owner.email,
            'department': owner.department, 'section': owner.section}


def _team_dict(team, user):
    owner = _owner(team)
    members = {owner.id: {'email': owner.email, 'status': 'accepted'}}
    for membership in team.memberships.all():
        members[membership.user_id] = {'email': membership.user.email, 'status': 'accepted'}
    insider = user.id in members or _is_teacher(user)
    for item in team.invitations.all():
        if item.status == InvitationStatus.PENDING and item.invited_user_id not in members:
            if insider or item.invited_user_id == user.id:
                members[item.invited_user_id] = {'email': item.invited_user.email, 'status': 'pending'}
    return {
        'id': str(team.id), 'name': team.name, 'description': team.description,
        'photo': f'/portal/media/team-photo/{team.id}/?v={team.photo.name}' if team.photo else '',
        'ownerEmail': owner.email, 'createdAt': _iso(team.created_at),
        'members': list(members.values()),
        'projects': [_project(p) for p in team.projects.all()] if insider else [],
    }


def _query(query):
    teacher_name = query.teacher.full_name if query.teacher else ''
    teacher_email = query.teacher.email if query.teacher else ''
    meta = 'Answered' if query.response else (f'To: {teacher_name} · Awaiting reply' if teacher_name else 'Awaiting teacher reply')
    return {
        'id': query.id, 'title': query.title, 'details': query.description,
        'submittedAt': _iso(query.created_at), 'answered': bool(query.response),
        'response': query.response, 'answeredAt': _iso(query.responded_at),
        'answeredBy': query.responded_by.full_name if query.responded_by else '',
        'meta': meta,
        'ownerEmail': query.asked_by.email, 'studentName': query.asked_by.full_name,
        'teacherId': query.teacher_id,
        'teacherName': teacher_name,
        'teacherEmail': teacher_email,
        'to': teacher_email or teacher_name,
        'toName': teacher_name,
        'toEmail': teacher_email,
    }


def _message(message, kind):
    return {
        'id': message.id, 'fromEmail': message.sender.email, 'fromName': message.sender.full_name,
        'text': message.content, 'sentAt': _iso(message.created_at),
        'attachment': {
            'path': f'/portal/media/{kind}/{message.id}/',
            'fileName': message.attachment_name or 'attachment',
            'mimeType': message.attachment_type,
        } if message.attachment else None,
    }


def _topics():
    owned = {}
    for team in Team.objects.select_related('leader', 'created_by'):
        owned.setdefault(_owner(team).id, team.name)
    return [{
        'Case': t.case_code, 'Title': t.title, 'Domain': t.domain, 'Level': t.level,
        'Team ID': (t.team.name if t.team else owned.get(t.selected_by_id)
                    or (t.selected_by.full_name if t.selected_by else '')),
        'Guide': t.guide, 'Status': str(t.get_status_display()),
    } for t in Topic.objects.select_related('team', 'selected_by')]


def _students_list():
    students = list(_students().order_by('full_name', 'email'))
    teams = list(Team.objects.select_related('leader', 'created_by').prefetch_related(
        'memberships__user', 'projects__owner', 'projects__topic', 'projects__files'
    ))
    student_teams_map = {s.email: [] for s in students}

    for team in teams:
        owner = _owner(team)
        accepted_users = [owner]
        for m in team.memberships.all():
            if m.user_id != owner.id:
                accepted_users.append(m.user)
        members_count = len(accepted_users)
        team_projects = [_project(p) for p in team.projects.all()]
        team_photo = f'/portal/media/team-photo/{team.id}/?v={team.photo.name}' if team.photo else ''

        for user in accepted_users:
            if user.email in student_teams_map:
                is_leader = (owner.id == user.id)
                teammates = []
                for other in accepted_users:
                    if other.id != user.id:
                        teammates.append({
                            'name': other.full_name,
                            'email': other.email,
                            'department': other.department,
                            'section': other.section,
                            'avatar': f'/portal/media/avatar/{other.id}/?v={other.avatar.name}' if getattr(other, 'avatar', None) and other.avatar.name else '',
                            'role': 'Team Leader' if other.id == owner.id else 'Team Member',
                            'isLeader': other.id == owner.id,
                        })
                student_teams_map[user.email].append({
                    'id': str(team.id),
                    'name': team.name,
                    'description': team.description,
                    'photo': team_photo,
                    'ownerEmail': owner.email,
                    'isLeader': is_leader,
                    'role': 'Team Leader' if is_leader else 'Team Member',
                    'membersCount': members_count,
                    'teammates': teammates,
                    'projects': team_projects,
                })

    student_projects_map = {s.id: [] for s in students}
    all_projects = Project.objects.filter(owner__in=students, team__isnull=True).select_related('owner', 'topic').prefetch_related('files')
    for p in all_projects:
        student_projects_map[p.owner_id].append(_project(p))

    from django.db.models import Count
    query_counts = dict(Query.objects.filter(asked_by__in=students).values('asked_by_id').annotate(c=Count('id')).values_list('asked_by_id', 'c'))

    result = []
    for s in students:
        s_teams = student_teams_map.get(s.email, [])
        s_projects = student_projects_map.get(s.id, [])
        result.append({
            'id': s.id,
            'name': s.full_name,
            'email': s.email,
            'department': s.department,
            'section': s.section,
            'avatar': f'/portal/media/avatar/{s.id}/?v={s.avatar.name}' if getattr(s, 'avatar', None) and s.avatar.name else '',
            'dateJoined': _iso(s.date_joined),
            'teams': s_teams,
            'hasTeam': bool(s_teams),
            'primaryTeam': s_teams[0] if s_teams else None,
            'projects': s_projects,
            'submissionCount': len(s_projects),
            'queriesCount': query_counts.get(s.id, 0),
        })
    return result


def _teams_directory_data():
    students = list(_students().order_by('full_name', 'email'))
    teams = list(Team.objects.select_related('leader', 'created_by').prefetch_related(
        'memberships__user', 'projects__owner', 'projects__topic', 'projects__files'
    ))

    teams_directory = []
    students_with_team = set()

    for team in teams:
        owner = _owner(team)
        members_raw = [owner]
        other_members = []
        for m in team.memberships.all():
            if m.user_id != owner.id:
                other_members.append(m.user)
        other_members.sort(key=lambda u: (u.full_name or u.email).lower())
        members_raw.extend(other_members)

        members_list = []
        for idx, u in enumerate(members_raw, 1):
            students_with_team.add(u.id)
            is_leader = (u.id == owner.id)
            members_list.append({
                'number': idx,
                'id': u.id,
                'name': u.full_name,
                'email': u.email,
                'department': u.department,
                'section': u.section,
                'avatar': f'/portal/media/avatar/{u.id}/?v={u.avatar.name}' if getattr(u, 'avatar', None) and u.avatar.name else '',
                'isLeader': is_leader,
                'role': 'Team Leader' if is_leader else 'Team Member',
            })

        teams_directory.append({
            'id': str(team.id),
            'name': team.name,
            'description': team.description,
            'photo': f'/portal/media/team-photo/{team.id}/?v={team.photo.name}' if team.photo else '',
            'ownerEmail': owner.email,
            'membersCount': len(members_list),
            'members': members_list,
            'projects': [_project(p) for p in team.projects.all()],
        })

    unassigned_students = []
    for idx, s in enumerate([s for s in students if s.id not in students_with_team], 1):
        unassigned_students.append({
            'number': idx,
            'id': s.id,
            'name': s.full_name,
            'email': s.email,
            'department': s.department,
            'section': s.section,
            'avatar': f'/portal/media/avatar/{s.id}/?v={s.avatar.name}' if getattr(s, 'avatar', None) and s.avatar.name else '',
            'hasTeam': False,
        })

    return teams_directory, unassigned_students


def _chat_unread_stats(user):
    if not user or not user.is_authenticated or _is_teacher(user):
        return {
            'direct': {},
            'directById': {},
            'teams': {},
            'totalDirect': 0,
            'totalTeam': 0,
            'total': 0,
        }
    direct_rows = Message.objects.filter(recipient=user, is_read=False).values('sender__email', 'sender_id').annotate(count=Count('id'))
    direct = {r['sender__email']: r['count'] for r in direct_rows}
    direct_by_id = {r['sender_id']: r['count'] for r in direct_rows}
    user_teams = Team.objects.filter(
        Q(memberships__user=user) | Q(leader=user) | Q(leader__isnull=True, created_by=user)
    ).distinct()
    team_rows = TeamMessage.objects.filter(team__in=user_teams).exclude(read_by=user).values('team_id').annotate(count=Count('id'))
    teams = {str(r['team_id']): r['count'] for r in team_rows}
    tot_dir = sum(direct.values())
    tot_team = sum(teams.values())
    return {
        'direct': direct,
        'directById': direct_by_id,
        'teams': teams,
        'totalDirect': tot_dir,
        'totalTeam': tot_team,
        'total': tot_dir + tot_team,
    }


def _chat_extra_fields(user):
    stats = _chat_unread_stats(user)
    return {
        'chatUnread': stats,
        'unreadChat': stats['totalDirect'],
        'unread_chat': stats['totalDirect'],
        'unreadTeamChat': stats['totalTeam'],
        'unread_team_chat': stats['totalTeam'],
        'unreadPerPeer': stats['direct'],
        'unread_per_peer': stats['direct'],
        'unreadPerTeam': stats['teams'],
        'unread_per_team': stats['teams'],
        'unread': user.notifications.filter(is_read=False).count(),
    }


def build_state(user):
    user = User.objects.get(pk=user.pk)
    projects = Project.objects.select_related('owner', 'topic').prefetch_related('files', 'shared_copies')
    teams = Team.objects.select_related('leader', 'created_by').prefetch_related(
        'memberships__user', 'invitations__invited_user',
        'projects__owner', 'projects__topic', 'projects__files', 'projects__shared_copies')
    queries = Query.objects.select_related('asked_by', 'responded_by', 'teacher')
    submissions, own = [], []
    if _is_teacher(user):
        submissions = [_submission(p) for p in projects.filter(team__isnull=True) if not _is_teacher(p.owner)]
    else:
        own = [_project(p) for p in projects.filter(owner=user, team__isnull=True)]
        queries = queries.filter(asked_by=user)
        teams = teams.filter(
            Q(memberships__user=user) | Q(leader=user) | Q(leader__isnull=True, created_by=user)
            | Q(invitations__invited_user=user, invitations__status=InvitationStatus.PENDING)).distinct()
    teams = list(teams)
    accounts = {u.email: _account(u) for u in _students()}
    for t in _teachers():
        accounts.setdefault(t.email, _account(t))
    for team in teams:
        for person in [_owner(team), *(m.user for m in team.memberships.all())]:
            accounts.setdefault(person.email, _account(person))
    notes = [n.to_dict() for n in user.notifications.all()[:30]]
    students_data = _students_list() if _is_teacher(user) else []
    teams_dir, unassigned = _teams_directory_data() if _is_teacher(user) else ([], [])
    stats = {
        'totalStudents': len(students_data),
        'total_students': len(students_data),
        'inTeams': sum(t['membersCount'] for t in teams_dir),
        'in_teams': sum(t['membersCount'] for t in teams_dir),
        'withoutTeam': len(unassigned),
        'without_team': len(unassigned),
        'activeTeams': len(teams_dir),
        'active_teams': len(teams_dir),
    } if _is_teacher(user) else {}
    return {
        'account': {**_account(user),
                    'avatar': f'/portal/media/avatar/{user.id}/?v={user.avatar.name}' if user.avatar else ''},
        'accounts': accounts,
        'students': students_data,
        'teamsDirectory': teams_dir,
        'teams_directory': teams_dir,
        'unassignedStudents': unassigned,
        'unassigned_students': unassigned,
        'studentsDirectory': {
            'teams': teams_dir,
            'unassigned': unassigned,
            'students': students_data,
            'stats': stats,
        } if _is_teacher(user) else None,
        'studentsStats': stats,
        'stats': stats,
        'projects': own,
        'submissions': submissions,
        'queries': [_query(q) for q in queries],
        'teams': [_team_dict(t, user) for t in teams],
        'topics': _topics(),
        'teachers': [_teacher_summary(u) for u in _teachers()],
        'unread': user.notifications.filter(is_read=False).count(),
        'notifications': [
            {
                'id': n['id'],
                'title': n['title'],
                'text': n['message'],
                'message': n['message'],
                'time': n['time_ago'],
                'time_ago': n['time_ago'],
                'notification_type': n.get('notification_type', ''),
                'tag': n.get('tag') or ('Queries' if n.get('notification_type') in ('question_received', 'teacher_reply', 'query_asked', 'query_answered') else ('Chat' if n.get('notification_type') == 'message' else ('Team chat' if n.get('notification_type') == 'team_message' else ''))),
                'action_url': (
                    ('/portal' + n['action_url']) if (n.get('action_url') and n['action_url'].startswith('/queries/'))
                    else (n.get('action_url') or ('/portal/queries/' if n.get('notification_type') in ('question_received', 'teacher_reply', 'query_asked', 'query_answered') else ''))
                ),
                'is_read': n.get('is_read', False),
            } for n in notes
        ],
        'teacherActivity': get_teacher_activity(None, user, {}) if _is_teacher(user) else None,
        **_chat_extra_fields(user),
    }


# ---------------------------------------------------------------- account

def get_state(request, user, data):
    return None


def get_students(request, user, data):
    teams_dir, unassigned = _teams_directory_data()
    all_students = _students_list()
    stats = {
        'totalStudents': len(all_students),
        'total_students': len(all_students),
        'inTeams': sum(t['membersCount'] for t in teams_dir),
        'in_teams': sum(t['membersCount'] for t in teams_dir),
        'withoutTeam': len(unassigned),
        'without_team': len(unassigned),
        'activeTeams': len(teams_dir),
        'active_teams': len(teams_dir),
    }

    # Query params for server-side filtering
    search = (request.GET.get('search') or request.GET.get('q') or '').strip().lower()
    team_filter = (request.GET.get('team') or 'all').strip().lower()
    dept_filter = (request.GET.get('department') or request.GET.get('dept') or 'all').strip()
    sec_filter = (request.GET.get('section') or request.GET.get('sec') or 'all').strip()

    filtered_teams = teams_dir
    filtered_unassigned = unassigned

    if team_filter == 'no_team':
        filtered_teams = []
    elif team_filter in ('in_team', 'teams'):
        filtered_unassigned = []

    if search or dept_filter != 'all' or sec_filter != 'all':
        matched_teams = []
        for t in filtered_teams:
            team_name_match = search and search in t['name'].lower()
            matching_members = []
            for m in t['members']:
                if dept_filter != 'all' and m['department'] != dept_filter:
                    continue
                if sec_filter != 'all' and str(m['section']) != str(sec_filter):
                    continue
                if search:
                    name_match = search in (m['name'] or '').lower()
                    email_match = search in (m['email'] or '').lower()
                    if not name_match and not email_match and not team_name_match:
                        continue
                matching_members.append(m)
            if matching_members:
                matched_teams.append({**t, 'members': matching_members, 'membersCount': len(matching_members)})
            elif team_name_match and dept_filter == 'all' and sec_filter == 'all':
                matched_teams.append(t)
        filtered_teams = matched_teams

        matched_unassigned = []
        for u in filtered_unassigned:
            if dept_filter != 'all' and u['department'] != dept_filter:
                continue
            if sec_filter != 'all' and str(u['section']) != str(sec_filter):
                continue
            if search:
                name_match = search in (u['name'] or '').lower()
                email_match = search in (u['email'] or '').lower()
                if not name_match and not email_match:
                    continue
            matched_unassigned.append(u)
        filtered_unassigned = matched_unassigned

    return {
        'students': all_students,
        'teams_directory': filtered_teams,
        'teamsDirectory': filtered_teams,
        'unassigned_students': filtered_unassigned,
        'unassignedStudents': filtered_unassigned,
        'teams': filtered_teams,
        'unassigned': filtered_unassigned,
        'stats': stats,
        'total_teams': len(teams_dir),
        'total_unassigned': len(unassigned),
        'showing_teams': len(filtered_teams),
        'showing_unassigned': len(filtered_unassigned),
    }


def get_student_detail(request, user, data, pk=None, email=None):
    if pk is not None:
        student = _students().filter(pk=pk).first()
    elif email is not None:
        student = _students().filter(email__iexact=email).first()
    else:
        ident = data.get('id') or data.get('email') or request.GET.get('id') or request.GET.get('email')
        if not ident:
            raise ApiError('Student ID or email is required.', 400)
        if str(ident).isdigit():
            student = _students().filter(pk=int(ident)).first()
        else:
            student = _students().filter(email__iexact=str(ident)).first()

    if not student:
        raise ApiError('Student not found.', 404)

    teams = list(Team.objects.filter(
        Q(memberships__user=student) | Q(leader=student) | Q(leader__isnull=True, created_by=student)
    ).select_related('leader', 'created_by').prefetch_related(
        'memberships__user', 'projects__owner', 'projects__topic', 'projects__files'
    ).distinct())

    student_teams = []
    for team in teams:
        owner = _owner(team)
        accepted_users = [owner]
        for m in team.memberships.all():
            if m.user_id != owner.id:
                accepted_users.append(m.user)
        is_leader = (owner.id == student.id)
        teammates = []
        for other in accepted_users:
            if other.id != student.id:
                teammates.append({
                    'id': other.id,
                    'name': other.full_name,
                    'email': other.email,
                    'department': other.department,
                    'section': other.section,
                    'avatar': f'/portal/media/avatar/{other.id}/?v={other.avatar.name}' if getattr(other, 'avatar', None) and other.avatar.name else '',
                    'role': 'Team Leader' if other.id == owner.id else 'Team Member',
                    'isLeader': other.id == owner.id,
                })
        student_teams.append({
            'id': str(team.id),
            'name': team.name,
            'description': team.description,
            'photo': f'/portal/media/team-photo/{team.id}/?v={team.photo.name}' if team.photo else '',
            'ownerEmail': owner.email,
            'isLeader': is_leader,
            'role': 'Team Leader' if is_leader else 'Team Member',
            'membersCount': len(accepted_users),
            'teammates': teammates,
            'projects': [_project(p) for p in team.projects.all()],
        })

    projects = list(Project.objects.filter(
        Q(owner=student) | Q(team__in=teams)
    ).select_related('owner', 'topic', 'reviewed_by').prefetch_related('files').distinct())

    queries = list(Query.objects.filter(asked_by=student).select_related('asked_by', 'responded_by'))

    return {
        'student': {
            'id': student.id,
            'name': student.full_name,
            'email': student.email,
            'department': student.department,
            'section': student.section,
            'avatar': f'/portal/media/avatar/{student.id}/?v={student.avatar.name}' if getattr(student, 'avatar', None) and student.avatar.name else '',
            'dateJoined': _iso(student.date_joined),
            'hasTeam': bool(student_teams),
            'teams': student_teams,
            'primaryTeam': student_teams[0] if student_teams else None,
            'projects': [_project(p) for p in projects],
            'queries': [_query(q) for q in queries],
            'submissionCount': len(projects),
            'queriesCount': len(queries),
        }
    }


def get_student_detail_by_email(request, user, data, email=None):
    return get_student_detail(request, user, data, email=email)


def get_teacher_activity(request=None, user=None, data=None):
    activity_type = 'all'
    if request is not None and hasattr(request, 'GET'):
        activity_type = (request.GET.get('type') or 'all').strip().lower()
    activities = []

    # If teacher has no notifications and no submissions/queries yet, auto-seed initial notifications
    if not user.notifications.exists() and not Project.objects.exists() and not Query.objects.exists():
        from core.views import seed_teacher_dashboard_notifications
        seed_teacher_dashboard_notifications(user)

    # 1. User's notifications
    for n in user.notifications.all()[:50]:
        n_type = n.notification_type
        if n_type in (NotificationType.QUESTION_RECEIVED, NotificationType.QUERY_ASKED) or 'question' in n.title.lower():
            cat = 'question'
            tag = 'Question'
            action_type = 'query'
        elif n_type in (NotificationType.REVIEW_QUEUE, NotificationType.SUBMISSION_STATUS) or 'submission' in n.title.lower():
            cat = 'submission'
            tag = 'Submission'
            action_type = 'submission'
        elif n_type in (NotificationType.PROJECT_FEEDBACK, NotificationType.PROJECT_APPROVED, NotificationType.PROJECT_REJECTED) or 'review' in n.title.lower():
            cat = 'review'
            tag = 'Review'
            action_type = 'submission'
        elif n_type in (NotificationType.MESSAGE, NotificationType.TEAM_MESSAGE) or 'chat' in n.title.lower() or 'message' in n.title.lower():
            cat = 'chat'
            tag = 'Chat'
            action_type = 'chat'
        else:
            cat = 'general'
            tag = n.tag or 'Activity'

        peer_email = ''
        action_id = ''
        if n.action_url:
            if 'email=' in n.action_url:
                peer_email = n.action_url.split('email=')[-1].split('&')[0]
            if 'id=' in n.action_url:
                action_id = n.action_url.split('id=')[-1].split('&')[0]

        activities.append({
            'id': f'notif-{n.id}',
            'source': 'notification',
            'type': cat,
            'tag': tag,
            'title': n.title,
            'message': n.message,
            'description': n.message,
            'is_read': n.is_read,
            'time': _iso(n.created_at),
            'time_ago': n.to_dict().get('time_ago') or _time_ago(n.created_at),
            'action_type': action_type,
            'action_id': action_id,
            'peer_email': peer_email,
        })

    # 2. Student Submissions
    submitted_statuses = (
        ProjectStatus.SUBMITTED, ProjectStatus.AWAITING_REVIEW,
        ProjectStatus.APPROVED, ProjectStatus.REJECTED, ProjectStatus.COMPLETED
    )
    for p in Project.objects.filter(status__in=submitted_statuses).select_related('owner', 'team').order_by('-updated_at')[:30]:
        created_dt = p.submitted_at or p.updated_at or p.created_at
        status_disp = _project_status(p)
        activities.append({
            'id': f'sub-{p.id}',
            'source': 'project',
            'type': 'submission',
            'tag': 'Submission',
            'title': 'New submission' if p.status in (ProjectStatus.AWAITING_REVIEW, ProjectStatus.SUBMITTED) else f'Submission: {p.title}',
            'message': f"{p.owner.full_name} submitted '{p.title}' for review.",
            'description': f"{p.owner.full_name} ({p.owner.email})" + (f" · Team: {p.team.name}" if p.team else ""),
            'student_name': p.owner.full_name,
            'student_email': p.owner.email,
            'project_id': str(p.id),
            'project_title': p.title,
            'status': status_disp,
            'is_read': True,
            'time': _iso(created_dt),
            'time_ago': _time_ago(created_dt),
            'action_type': 'submission',
            'action_id': str(p.id),
        })

    # 3. Student Questions / Queries
    for q in Query.objects.select_related('asked_by', 'responded_by', 'teacher').order_by('-created_at')[:30]:
        teacher_label = f" · To: {q.teacher.full_name}" if q.teacher else ""
        activities.append({
            'id': f'query-{q.id}',
            'source': 'query',
            'type': 'question',
            'tag': 'Question',
            'title': f'Question received: {q.title}',
            'message': f"{q.asked_by.full_name} asked: '{q.description[:120]}'",
            'description': f"From {q.asked_by.full_name} ({q.asked_by.email})" + (f" · Answered by {q.responded_by.full_name}" if q.responded_by else (teacher_label or " · Awaiting teacher reply")),
            'student_name': q.asked_by.full_name,
            'student_email': q.asked_by.email,
            'teacher_name': q.teacher.full_name if q.teacher else '',
            'teacher_id': q.teacher_id,
            'query_id': q.id,
            'is_answered': bool(q.response),
            'is_read': bool(q.response),
            'time': _iso(q.created_at),
            'time_ago': _time_ago(q.created_at),
            'action_type': 'query',
            'action_id': str(q.id),
        })

    # 4. Teacher Reviews
    for p in Project.objects.filter(reviewed_at__isnull=False).select_related('owner', 'reviewed_by').order_by('-reviewed_at')[:30]:
        status_disp = _project_status(p)
        activities.append({
            'id': f'review-{p.id}',
            'source': 'review',
            'type': 'review',
            'tag': 'Review',
            'title': f'Review completed: {p.title}',
            'message': f"Reviewed '{p.title}' - Status: {status_disp}." + (f" Remark: {p.feedback}" if p.feedback else ""),
            'description': f"Student: {p.owner.full_name} · Reviewed by {p.reviewed_by.full_name if p.reviewed_by else 'Teacher'}",
            'student_name': p.owner.full_name,
            'project_id': str(p.id),
            'project_title': p.title,
            'status': status_disp,
            'is_read': True,
            'time': _iso(p.reviewed_at),
            'time_ago': _time_ago(p.reviewed_at),
            'action_type': 'submission',
            'action_id': str(p.id),
        })

    # Sort all activities by timestamp descending
    activities.sort(key=lambda x: x.get('time') or '', reverse=True)

    # Compute counts
    counts = {
        'all': len(activities),
        'submissions': sum(1 for a in activities if a['type'] == 'submission'),
        'questions': sum(1 for a in activities if a['type'] == 'question'),
        'reviews': sum(1 for a in activities if a['type'] == 'review'),
        'chat': sum(1 for a in activities if a['type'] == 'chat'),
    }

    if activity_type == 'submissions':
        filtered = [a for a in activities if a['type'] == 'submission']
    elif activity_type in ('questions', 'queries'):
        filtered = [a for a in activities if a['type'] == 'question']
    elif activity_type == 'reviews':
        filtered = [a for a in activities if a['type'] == 'review']
    elif activity_type == 'chat':
        filtered = [a for a in activities if a['type'] == 'chat']
    else:
        filtered = activities

    return {
        'title': 'Teacher activity',
        'subtitle': 'Updates from your project workspace.',
        'filter': activity_type,
        'counts': counts,
        'unread': user.notifications.filter(is_read=False).count(),
        'activities': filtered[:50],
    }


def update_profile(request, user, data):
    user.full_name = _text(data, 'name', 150, 'Enter your name.')
    if _is_teacher(user):
        if data.get('post') not in POSTS:
            raise ApiError('Choose a valid position.')
        user.post = data['post']
    else:
        if data.get('department') not in DEPARTMENTS or data.get('section') not in SECTIONS:
            raise ApiError('Choose a valid department and section.')
        user.department, user.section = data['department'], data['section']
    avatar = _image(request, 'avatar', MAX_AVATAR)
    if avatar:
        _discard(user.avatar)
        user.avatar = avatar
    user.save()


def _heir(team, leaving):
    owner = _owner(team)
    if owner.id != leaving.id:
        return owner
    membership = team.memberships.select_related('user').exclude(user=leaving).order_by('joined_at').first()
    return membership.user if membership else None


def delete_profile(request, user, data):
    for team in Team.objects.filter(Q(leader=user) | Q(created_by=user)):
        heir = _heir(team, user)
        if not heir:
            _delete_team(team)
            continue
        if _owner(team).id == user.id:
            team.leader = heir
        if team.created_by_id == user.id:
            team.created_by = heir
        team.save()
    for project in Project.objects.select_related('team__leader', 'team__created_by').filter(owner=user):
        if project.team:  # work shared with a team outlives its submitter
            project.owner = _owner(project.team)
            project.save()
        else:
            _delete_project(project)
    Topic.objects.filter(selected_by=user, team__isnull=True).update(
        selected_by=None, selected_at=None, status=TopicStatus.AVAILABLE)
    for messages in (user.sent_messages, user.received_messages, user.team_messages_sent):
        _discard(*(m.attachment for m in messages.all()))
    _discard(user.avatar)
    user.delete()
    return {'message': 'Profile and workspace deleted.'}


def read_notifications(request, user, data):
    user.notifications.filter(is_read=False).update(is_read=True, read_at=timezone.now())


# ---------------------------------------------------------------- projects

def _delete_project(project):
    _discard(*(f.file for f in project.files.all()))
    project.delete()  # also frees the topic, see Project.delete


def _set_file(project, file, user, content_type=''):
    old = _latest_file(project)
    ProjectFile.objects.create(
        project=project, file=file, filename=file.name[:255], file_size=file.size,
        file_type=(content_type or getattr(file, 'content_type', '') or '')[:100], uploaded_by=user)
    if old:
        _discard(old.file)
        old.delete()
    project.refresh_from_db()  # saving a ProjectFile can move status and progress


def create_project(request, user, data):
    """A direct submission for review, personal or on behalf of a team."""
    title = _text(data, 'title', 120, 'Enter a project name.')
    note = _text(data, 'note', 2000)
    progress_val = _progress(data)
    file = _upload(request)
    if progress_val == 'completed' and not file:
        raise ApiError('Attach a project file to submit a completed project.')
    if file:
        progress = 'completed' if progress_val == 'completed' else 'in_progress'
    else:
        progress = 'not_started'
    team = _team(data['team_id'], user) if data.get('team_id') else None
    project = Project.objects.create(
        title=title, description=note, owner=user, team=team, progress=PROGRESS[progress],
        status=ProjectStatus.AWAITING_REVIEW if file else ProjectStatus.NOT_STARTED,
        attachment_version=1 if file else 0)
    if file:
        _set_file(project, file, user)
        _notify_teachers('New submission', f"{user.full_name} submitted '{title}' for review.",
                         NotificationType.REVIEW_QUEUE)


def select_topic(request, user, data):
    case = _text(data, 'case', 50, 'Choose a topic.')
    topic = Topic.objects.filter(case_code__iexact=case).first()
    if not topic:
        raise ApiError('This topic could not be found.', 404)
    teams = list(_teams_of(user).select_related('leader', 'created_by').prefetch_related('memberships'))
    if any(_owner(t).id != user.id for t in teams):
        raise ApiError('Your team leader chooses the topic for your team.', 403)
    # One active topic per student or team, and one student or team per topic.
    people = {user.id} | {m.user_id for t in teams for m in t.memberships.all()}
    held = Topic.objects.filter(Q(selected_by__in=people) | Q(team__in=teams)).exclude(
        status__in=(TopicStatus.AVAILABLE, TopicStatus.COMPLETED)).first()
    if held and held.id == topic.id:
        raise ApiError('That project has already been chosen.', 409)
    if held:
        raise ApiError(f'You already chose “{held.title}”. Delete that project to pick another topic.', 409)
    now = timezone.now()
    claimed = Topic.objects.filter(
        pk=topic.pk, status=TopicStatus.AVAILABLE, team__isnull=True, selected_by__isnull=True,
    ).update(selected_by=user, selected_at=now, status=TopicStatus.SELECTED)
    if not claimed:
        raise ApiError('This topic has already been selected by another team.', 409)
    Project.objects.create(title=topic.title[:200], topic=topic, owner=user, is_selected=True,
                           selected_at=now, status=ProjectStatus.NOT_STARTED)


def edit_project(request, user, data, pk):
    project = _personal(pk, user)
    project.title = _text(data, 'name', 120, 'Enter a project name.')
    project.description = _text(data, 'description', 2000)
    project.save()


def delete_project(request, user, data, pk):
    project = Project.objects.filter(pk=pk).first()
    if project and project.team_id:
        _team(project.team_id, user, owner=True)
    else:
        project = _personal(pk, user)
    _delete_project(project)


def set_progress(request, user, data, pk):
    project, progress = _personal(pk, user), _progress(data)
    has_file = bool(_latest_file(project))
    if not has_file:
        raise ApiError('Attach a project file before updating progress.', 400)
    if progress == 'not_started':
        raise ApiError('Remove the attached file to mark the project as not started.', 400)
    project.progress = PROGRESS[progress]
    if progress == 'completed':
        if project.status in (ProjectStatus.NOT_STARTED, ProjectStatus.IN_PROGRESS, ProjectStatus.DRAFT):
            project.status = ProjectStatus.COMPLETED
    elif progress == 'in_progress':
        if project.status in (ProjectStatus.NOT_STARTED, ProjectStatus.COMPLETED, ProjectStatus.DRAFT):
            project.status = ProjectStatus.IN_PROGRESS
    project.save()


def attach_file(request, user, data, pk):
    project = _personal(pk, user)
    _set_file(project, _upload(request, required=True), user)
    if hasattr(project, '_prefetched_objects_cache'):
        project._prefetched_objects_cache.pop('files', None)
    project.refresh_from_db()
    if project.progress < PROGRESS['in_progress']:
        project.progress = PROGRESS['in_progress']
    if project.status in (ProjectStatus.NOT_STARTED, ProjectStatus.DRAFT):
        project.status = ProjectStatus.IN_PROGRESS
    project.attachment_version += 1
    project.save()


def remove_file(request, user, data, pk):
    project = _personal(pk, user)
    file = ProjectFile.objects.filter(project=project).order_by('-uploaded_at').first()
    if not file:
        raise ApiError('This project has no attached file.', 404)
    _discard(file.file)
    file.delete()
    if hasattr(project, '_prefetched_objects_cache'):
        project._prefetched_objects_cache.pop('files', None)
    project.refresh_from_db()
    has_remaining = ProjectFile.objects.filter(project=project).exists()
    if not has_remaining:
        project.progress = PROGRESS['not_started']
        if project.status in (ProjectStatus.IN_PROGRESS, ProjectStatus.COMPLETED, ProjectStatus.DRAFT):
            project.status = ProjectStatus.NOT_STARTED
    elif project.progress >= 100:  # "completed" needs a file
        project.progress = PROGRESS['in_progress']
    project.attachment_version += 1
    project.save()


def share_project(request, user, data, pk):
    project = _personal(pk, user)
    team = _team(data.get('team_id'), user, owner=True)
    snapshot = _snapshot(project)
    old = Project.objects.filter(team=team, shared_from=project).first()
    if old and old.share_snapshot == snapshot:
        raise ApiError(f'This project is already shared with {team.name}.', 409)
    copy = Project.objects.create(
        title=project.title, description=project.description, owner=user, team=team,
        progress=project.progress, status=ProjectStatus.AWAITING_REVIEW, feedback=project.feedback,
        attachment_version=project.attachment_version, shared_from=project, share_snapshot=snapshot)
    source = _latest_file(project)
    if source:
        try:
            with source.file.open('rb') as handle:
                content = ContentFile(handle.read(), name=source.filename)
        except OSError:
            raise ApiError('The project file is unavailable. Attach it again before sharing.')
        _set_file(copy, content, user, source.file_type)
    if old:
        _delete_project(old)
    for membership in team.memberships.select_related('user').exclude(user=user):
        create_notification(membership.user, 'Project shared',
                            f"{user.full_name} shared '{copy.title}' with {team.name}.",
                            NotificationType.PROJECT_UPDATE)
    if not old:
        _notify_teachers('Team submission', f"{team.name} submitted '{copy.title}'.",
                         NotificationType.REVIEW_QUEUE)


def review_project(request, user, data, pk):
    project = Project.objects.select_related('owner').filter(pk=pk).first()
    if not project:
        raise ApiError('This project could not be found.', 404)
    status = data.get('status')
    if not isinstance(status, str) or status not in REVIEW:
        raise ApiError('Choose a valid review status.')
    project.status, project.feedback = REVIEW[status], _text(data, 'remark', 5000)
    project.reviewed_by, project.reviewed_at = user, timezone.now()
    project.save()
    create_notification(
        project.owner, f'Project review: {status}',
        f"{user.full_name} reviewed '{project.title}'. {project.feedback}".strip(),
        NotificationType.PROJECT_FEEDBACK)


# ---------------------------------------------------------------- topics

TOPIC_COLUMNS = {
    'case': 'case_code', 'case id': 'case_code', 'case_code': 'case_code',
    'title': 'title', 'topic': 'title', 'project title': 'title', 'case title': 'title',
    'domain': 'domain', 'level': 'level', 'guide': 'guide',
}


def upload_topics(request, user, data):
    """Add topics, or update their details by case code. Selections are never touched."""
    file = _upload(request, required=True)
    filename = getattr(file, 'name', '').lower()
    content_type = getattr(file, 'content_type', '')
    raw_bytes = file.read()
    is_pdf = filename.endswith('.pdf') or content_type == 'application/pdf' or raw_bytes.startswith(b'%PDF')

    if is_pdf:
        try:
            from core.pdf_topics import parse_topics_from_pdf
            rows = parse_topics_from_pdf(io.BytesIO(raw_bytes))
        except Exception as e:
            raise ApiError(f'Failed to parse PDF file: {str(e)}')
        if not rows:
            raise ApiError('The PDF file needs a table or list with Case and Title columns.')
    else:
        try:
            text = raw_bytes.decode('utf-8-sig').strip()
        except UnicodeDecodeError:
            raise ApiError('Upload a UTF-8 CSV, TSV, TXT, JSON or PDF file.')
        try:
            rows = json.loads(text)
        except ValueError:
            header = text.split('\n', 1)[0]
            delimiter = max(',;\t|', key=header.count)
            try:
                rows = list(csv.DictReader(io.StringIO(text), delimiter=delimiter))
            except csv.Error:
                raise ApiError('The file could not be read as a table.')
    parsed = []
    for row in rows if isinstance(rows, list) else [rows]:
        if not isinstance(row, dict):
            continue
        item = {}
        for key, value in row.items():
            field = TOPIC_COLUMNS.get(str(key or '').strip().lower())
            if field and value not in (None, ''):
                item[field] = str(value).strip()[:Topic._meta.get_field(field).max_length]
        if item.get('case_code') and item.get('title'):
            parsed.append(item)
    if not parsed:
        raise ApiError('The file needs a header row with Case and Title columns.')
    for item in parsed:
        Topic.objects.update_or_create(case_code=item.pop('case_code'), defaults=item)


# ---------------------------------------------------------------- teams

def create_team(request, user, data):
    team = Team.objects.create(
        name=_text(data, 'name', 80, 'Enter a team name to continue.'),
        description=_text(data, 'description', 220),
        photo=_image(request, 'photo', MAX_PHOTO), created_by=user, leader=user)
    TeamMember.objects.create(team=team, user=user, role='Leader')


def edit_team(request, user, data, pk):
    team = _team(pk, user, owner=True)
    team.name = _text(data, 'name', 80, 'Enter a team name to continue.')
    team.description = _text(data, 'description', 220)
    photo = _image(request, 'photo', MAX_PHOTO)
    if photo:
        _discard(team.photo)
        team.photo = photo
    team.save()


def _delete_team(team):
    for project in team.projects.all():
        _delete_project(project)
    _discard(team.photo, *(m.attachment for m in team.messages.all()))
    team.delete()


def delete_team(request, user, data, pk):
    _delete_team(_team(pk, user, owner=True))


def invite(request, user, data, pk):
    team = _team(pk, user, owner=True)
    student = _students().filter(email__iexact=_text(data, 'email', 254, 'Enter an email address.')).first()
    if not student:
        raise ApiError('No student account was found with that email.', 404)
    if _is_member(team, student) or team.invitations.filter(
            invited_user=student, status=InvitationStatus.PENDING).exists():
        raise ApiError('This student is already a member or has a pending invitation.', 409)
    TeamInvitation.objects.create(team=team, invited_by=user, invited_user=student)
    create_notification(student, 'Team invitation', f'{user.full_name} invited you to join {team.name}.',
                        NotificationType.TEAM_INVITE)


def respond_invite(request, user, data, pk):
    accept = data.get('accept')
    if not isinstance(accept, bool):
        raise ApiError('Accept or decline the invitation.')
    pending = list(TeamInvitation.objects.select_related('team').filter(
        team_id=pk, invited_user=user, status=InvitationStatus.PENDING))
    if not pending:
        raise ApiError('This team invitation is no longer available.', 404)
    team = pending[0].team
    for item in pending:
        item.status = InvitationStatus.ACCEPTED if accept else InvitationStatus.REJECTED
        item.responded_at = timezone.now()
        item.save()
    if accept:
        TeamMember.objects.get_or_create(team=team, user=user, defaults={'role': 'Member'})
    create_notification(
        _owner(team), f"Invitation {'accepted' if accept else 'declined'}",
        f"{user.full_name} {'joined' if accept else 'declined to join'} {team.name}.",
        NotificationType.TEAM_INVITE_ACCEPTED if accept else NotificationType.TEAM_INVITE_REJECTED)


# ---------------------------------------------------------------- queries

def ask(request, user, data):
    title = _text(data, 'title', 200, 'Enter a question subject.')
    details = _text(data, 'details', 5000, 'Enter the question details.')
    teacher_val = data.get('teacher') or data.get('teacher_id') or data.get('to') or data.get('teacher_email')
    target_teacher = None
    if teacher_val is not None and str(teacher_val).strip():
        val = str(teacher_val).strip()
        if val.isdigit():
            target_teacher = User.objects.filter(pk=int(val)).first()
        if not target_teacher:
            target_teacher = User.objects.filter(email__iexact=val).first()
        if not target_teacher:
            target_teacher = User.objects.filter(full_name__iexact=val).first()
    if not target_teacher:
        target_teacher = _teachers().first()

    query = Query.objects.create(
        title=title,
        description=details,
        asked_by=user,
        teacher=target_teacher
    )
    if target_teacher:
        create_notification(
            target_teacher,
            'Question received',
            f"{user.full_name} asked: {title}",
            NotificationType.QUESTION_RECEIVED,
            action_url=f"/portal/queries/?id={query.id}",
            tag='Queries'
        )
    else:
        _notify_teachers('Question received', f'{user.full_name} asked: {title}', NotificationType.QUESTION_RECEIVED, tag='Queries', action_url=f"/portal/queries/?id={query.id}")
    return {'id': query.id, 'query': _query(query)}


def _own_query(pk, user):
    query = Query.objects.filter(pk=pk, asked_by=user).first()
    if not query:
        raise ApiError('This question is no longer available.', 404)
    return query


def edit_query(request, user, data, pk):
    query = _own_query(pk, user)
    query.title = _text(data, 'title', 200, 'Enter a question subject.')
    query.description = _text(data, 'details', 5000, 'Enter the question details.')
    teacher_val = data.get('teacher') or data.get('teacher_id') or data.get('to') or data.get('teacher_email')
    if teacher_val is not None and str(teacher_val).strip():
        val = str(teacher_val).strip()
        target_teacher = User.objects.filter(pk=int(val)).first() if val.isdigit() else None
        if not target_teacher:
            target_teacher = User.objects.filter(email__iexact=val).first() or User.objects.filter(full_name__iexact=val).first()
        if target_teacher:
            query.teacher = target_teacher
    query.response, query.responded_by, query.responded_at = '', None, None
    query.status = QueryStatus.OPEN
    query.save()
    return {'id': query.id, 'query': _query(query)}


def delete_query(request, user, data, pk):
    _own_query(pk, user).delete()


def answer(request, user, data, pk):
    query = Query.objects.select_related('asked_by', 'teacher').filter(pk=pk).first()
    if not query:
        raise ApiError('This student question is no longer available.', 404)
    query.response = _text(data, 'response', 5000, 'Write an answer to continue.')
    query.responded_by, query.responded_at, query.status = user, timezone.now(), QueryStatus.ANSWERED
    if not query.teacher:
        query.teacher = user
    query.save()
    create_notification(
        query.asked_by,
        'Teacher reply',
        f"{user.full_name} answered '{query.title}'.",
        NotificationType.TEACHER_REPLY,
        action_url=f"/portal/queries/?id={query.id}",
        tag='Queries'
    )
    return {'id': query.id, 'query': _query(query)}


# ---------------------------------------------------------------- chat

def _peer(pk, user):
    peer = _students().filter(pk=pk).exclude(pk=user.pk).first()
    if not peer:
        raise ApiError('This student account is not available for chat.', 404)
    return peer


def _chat_payload(request, data):
    text, file = _text(data, 'message', 2000), _upload(request, 'attachment')
    if not text and not file:
        raise ApiError('Write a message or attach a file before sending.')
    payload = {'content': text}
    if file:
        payload.update(attachment=file, attachment_name=file.name[:255], attachment_size=file.size,
                       attachment_type=(file.content_type or 'application/octet-stream')[:100])
    return payload


def _latest(queryset):
    return list(queryset.select_related('sender').order_by('-created_at', '-id')[:200])[::-1]


def team_chat(request, user, data, pk):
    team = _team(pk, user)
    mark_team_messages_as_read(team, user)
    return {
        'messages': [_message(m, 'team-message') for m in _latest(team.messages.all())],
        **_chat_extra_fields(user),
    }


def send_team_chat(request, user, data, pk):
    team = _team(pk, user)
    TeamMessage.objects.create(team=team, sender=user, **_chat_payload(request, data)).read_by.add(user)
    update_team_unread_notifications(team, user)
    return team_chat(request, user, data, pk)


def direct_chat(request, user, data, pk):
    peer = _peer(pk, user)
    mark_direct_messages_as_read(peer, user)
    return {
        'messages': [_message(m, 'message') for m in _latest(Message.objects.filter(
            Q(sender=user, recipient=peer) | Q(sender=peer, recipient=user)))],
        **_chat_extra_fields(user),
    }


def send_direct_chat(request, user, data, pk):
    peer = _peer(pk, user)
    Message.objects.create(sender=user, recipient=peer, **_chat_payload(request, data))
    update_direct_message_unread_notifications(user, peer)
    return direct_chat(request, user, data, pk)


def chat_unread(request, user, data):
    notes = [n.to_dict() for n in user.notifications.all()[:30]]
    return {
        **_chat_extra_fields(user),
        'notifications': [
            {
                'id': n['id'],
                'title': n['title'],
                'text': n['message'],
                'message': n['message'],
                'time': n['time_ago'],
                'time_ago': n['time_ago'],
                'notification_type': n.get('notification_type', ''),
                'tag': n.get('tag') or ('Chat' if n.get('notification_type') == 'message' else ('Team chat' if n.get('notification_type') == 'team_message' else '')),
                'action_url': n.get('action_url') or ('/portal/queries/' if n.get('notification_type') in ('question_received', 'teacher_reply', 'query_asked', 'query_answered') else ''),
                'is_read': n.get('is_read', False),
            } for n in notes
        ],
    }


def mark_direct_read(request, user, data, pk):
    peer = _peer(pk, user)
    mark_direct_messages_as_read(peer, user)
    return {
        'success': True,
        **_chat_extra_fields(user),
    }


def mark_team_read(request, user, data, pk):
    team = _team(pk, user)
    mark_team_messages_as_read(team, user)
    return {
        'success': True,
        **_chat_extra_fields(user),
    }


# ---------------------------------------------------------------- files

def media(request, user, data, kind, pk):
    """Serve a stored file to the people allowed to see its parent record."""
    field, name = None, ''
    if kind == 'project':
        project = Project.objects.select_related('team').filter(pk=pk).first()
        if project and (_is_teacher(user) or (
                _is_member(project.team, user) if project.team else project.owner_id == user.id)):
            file = _latest_file(project)
            if file:
                field, name = file.file, file.filename
    elif kind == 'team-message':
        message = TeamMessage.objects.select_related('team').filter(pk=pk).first()
        if message and _is_member(message.team, user):
            field, name = message.attachment, message.attachment_name
    elif kind == 'message':
        message = Message.objects.filter(Q(sender=user) | Q(recipient=user), pk=pk).first()
        if message:
            field, name = message.attachment, message.attachment_name
    elif kind == 'team-photo':
        team = Team.objects.filter(pk=pk).first()
        if team and (_is_teacher(user) or _is_member(team, user) or team.invitations.filter(
                invited_user=user, status=InvitationStatus.PENDING).exists()):
            field = team.photo
    elif kind == 'avatar' and pk == user.id:
        field = user.avatar
    if not field:
        raise ApiError('The attached file is not available.', 404)
    try:
        handle = field.open('rb')
    except OSError:
        raise ApiError('The attached file is not available.', 404)
    name = name or field.name.rsplit('/', 1)[-1]
    response = FileResponse(handle, as_attachment=True, filename=name,
                            content_type=mimetypes.guess_type(name)[0] or 'application/octet-stream')
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response
