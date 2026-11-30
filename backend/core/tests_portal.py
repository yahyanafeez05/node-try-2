import re
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings

from core.models import AuthToken, Project, Team, Topic, User

MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA)
class PortalApiTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        call_command('seed_topics', stdout=_Quiet())
        self.users = {}
        for name, kind in (('ann', 'student'), ('bob', 'student'), ('cat', 'student'), ('prof', 'teacher')):
            user = User.objects.create_user(f'{name}@example.com', 'Xk29!pass', full_name=name.title(),
                                            department='CSE', account_type=kind, section='1')
            self.users[name] = (user, AuthToken.create_for_user(user).key)

    def call(self, who, method, path, data=None, status=200, form=False):
        headers = {'Authorization': f'Bearer {self.users[who][1]}'} if who else {}
        kwargs = {'data': data or {}} if form else {'data': data or {}, 'content_type': 'application/json'}
        if method == 'get':
            kwargs = {}
        response = getattr(self.client, method)(f'/api/portal/{path}', headers=headers, **kwargs)
        if status:
            self.assertEqual(response.status_code, status, response.content if not response.streaming else path)
        return response

    def state(self, who):
        return self.call(who, 'get', 'state/').json()['state']

    def file(self, name='a.txt', body=b'hello'):
        return SimpleUploadedFile(name, body, content_type='text/plain')

    def team(self):
        self.call('ann', 'post', 'teams/', {'name': 'Alpha'}, form=True)
        team = Team.objects.get()
        self.call('ann', 'post', f'teams/{team.id}/invite/', {'email': 'bob@example.com'})
        self.call('bob', 'post', f'teams/{team.id}/respond/', {'accept': True})
        return team

    def test_only_bearer_tokens_authenticate(self):
        self.call(None, 'get', 'state/', status=401)
        self.assertEqual(self.client.get('/api/portal/state/?user_id=1').status_code, 401)
        self.assertEqual(self.client.get('/api/portal/state/', headers={'X-User-Email': 'ann@example.com'}).status_code, 401)

    def test_legacy_endpoints_are_closed(self):
        from core.urls import urlpatterns
        headers = {'Authorization': f"Bearer {self.users['ann'][1]}"}
        for pattern in urlpatterns:
            path = re.sub(r'<[^>]+>', '1', str(pattern.pattern))
            for prefix in ('', 'api/', 'auth/', 'api/auth/'):
                if pattern.name in ('auth-register', 'auth-login', 'auth-logout', 'register', 'login', 'logout'):
                    continue
                with self.subTest(prefix + path):
                    self.assertEqual(self.client.get(f'/{prefix}{path}', headers=headers).status_code, 404)
        for name in ('login', 'register'):
            self.assertEqual(self.client.get(f'/api/auth/{name}/').status_code, 200)
        login = self.client.post('/api/auth/login/', {'email': 'ann@example.com', 'password': 'Xk29!pass'}, content_type='application/json')
        token = {'Authorization': 'Bearer ' + login.json()['token']}
        self.assertEqual(self.client.post('/api/auth/logout/', headers=token).status_code, 200)
        self.call('ann', 'get', 'state/', status=401)

    def test_topic_is_exclusive_and_one_per_student(self):
        self.call('ann', 'post', 'topics/select/', {'case': 'H1'})
        self.call('bob', 'post', 'topics/select/', {'case': 'H1'}, 409)
        self.call('ann', 'post', 'topics/select/', {'case': 'H2'}, 409)
        self.call('prof', 'post', 'topics/select/', {'case': 'H3'}, 403)
        pk = self.state('ann')['projects'][0]['id']
        self.call('bob', 'delete', f'projects/{pk}/', status=404)
        self.call('ann', 'delete', f'projects/{pk}/')
        self.call('bob', 'post', 'topics/select/', {'case': 'H1'})

    def test_project_review_flow_and_file_privacy(self):
        self.call('ann', 'post', 'topics/select/', {'case': 'H1'})
        pk = self.state('ann')['projects'][0]['id']
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'not_started')
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'completed'}, 400)
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'in_progress'}, 400)
        self.call('bob', 'post', f'projects/{pk}/file/', {'file': self.file()}, 404, form=True)
        self.call('ann', 'post', f'projects/{pk}/file/', {'file': self.file()}, form=True)
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'in_progress')
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'not_started'}, 400)
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'completed'})
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'completed')
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'in_progress'})
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'in_progress')
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'completed'})
        path = f'media/project/{pk}/'
        self.assertEqual(b''.join(self.call('ann', 'get', path).streaming_content), b'hello')
        self.assertEqual(b''.join(self.call('prof', 'get', path).streaming_content), b'hello')
        self.call('bob', 'get', path, status=404)
        self.call('ann', 'post', f'projects/{pk}/review/', {'status': 'Approved'}, 403)
        self.call('prof', 'post', f'projects/{pk}/review/', {'status': 'Needs changes', 'remark': 'More tests'})
        project = self.state('ann')['projects'][0]
        self.assertEqual((project['status'], project['remark'], project['progress']),
                         ('Needs changes', 'More tests', 'completed'))
        self.call('ann', 'delete', f'projects/{pk}/file/')
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'not_started')

    def test_share_to_team(self):
        team = self.team()
        self.call('ann', 'post', 'topics/select/', {'case': 'H1'})
        self.call('bob', 'post', 'topics/select/', {'case': 'H2'}, 403)
        pk = self.state('ann')['projects'][0]['id']
        self.call('ann', 'post', f'projects/{pk}/file/', {'file': self.file()}, form=True)
        self.call('ann', 'post', f'projects/{pk}/share/', {'team_id': str(team.id)})
        self.call('ann', 'post', f'projects/{pk}/share/', {'team_id': str(team.id)}, 409)
        self.assertEqual(self.state('ann')['projects'][0]['sharedTeamIds'], [str(team.id)])
        self.call('ann', 'patch', f'projects/{pk}/', {'name': 'New name', 'description': ''})
        self.assertEqual(self.state('ann')['projects'][0]['sharedTeamIds'], [])
        self.call('ann', 'post', f'projects/{pk}/share/', {'team_id': str(team.id)})
        shared = self.state('bob')['teams'][0]['projects']
        self.assertEqual([(p['name'], p['fileName']) for p in shared], [('New name', 'a.txt')])
        self.call('bob', 'get', f"media/project/{shared[0]['id']}/")
        self.call('cat', 'get', f"media/project/{shared[0]['id']}/", status=404)
        self.call('bob', 'delete', f"projects/{shared[0]['id']}/", status=403)
        self.call('ann', 'delete', f"projects/{shared[0]['id']}/")
        self.assertEqual(Topic.objects.get(case_code='H1').status, 'selected')

    def test_team_permissions(self):
        team = self.team()
        self.call('bob', 'post', f'teams/{team.id}/', {'name': 'X'}, 403, form=True)
        self.call('cat', 'delete', f'teams/{team.id}/', status=404)
        self.call('cat', 'post', f'teams/{team.id}/respond/', {'accept': True}, 404)
        self.call('ann', 'post', f'teams/{team.id}/invite/', {'email': 'bob@example.com'}, 409)
        self.call('ann', 'post', f'teams/{team.id}/invite/', {'email': 'prof@example.com'}, 404)
        self.assertEqual(self.state('cat')['teams'], [])

    def test_chat_privacy(self):
        team = self.team()
        self.call('bob', 'post', f'chat/team/{team.id}/', {'message': 'hi', 'attachment': self.file()}, form=True)
        message = self.call('ann', 'get', f'chat/team/{team.id}/').json()['messages'][0]
        self.call('ann', 'get', message['attachment']['path'].replace('/portal/', ''))
        self.call('cat', 'get', message['attachment']['path'].replace('/portal/', ''), status=404)
        self.call('cat', 'get', f'chat/team/{team.id}/', status=404)
        bob = self.users['bob'][0].id
        self.call('ann', 'post', f'chat/direct/{bob}/', {'message': 'secret'}, form=True)
        self.assertEqual(self.call('cat', 'get', f'chat/direct/{bob}/').json()['messages'], [])
        self.call('ann', 'post', f'chat/direct/{bob}/', {'message': ' '}, 400, form=True)

    def test_queries(self):
        # 1. Ask a question with specific 'teacher' recipient
        self.call('ann', 'post', 'queries/', {'title': 'Q', 'details': 'D', 'teacher': 'prof@example.com'})
        ann_query = self.state('ann')['queries'][0]
        self.assertEqual(ann_query['teacherEmail'], 'prof@example.com')
        self.assertEqual(ann_query['teacherName'], 'Prof')
        self.assertIn('To: Prof', ann_query['meta'])

        # 2. Teacher receives notification on notification board
        prof_state = self.state('prof')
        pk = prof_state['queries'][0]['id']
        query_note = next(n for n in prof_state['notifications'] if n['notification_type'] == 'question_received')
        self.assertEqual(query_note['tag'], 'Queries')
        self.assertIn('Ann asked: Q', query_note['text'])
        self.assertIn('/portal/queries/', query_note['action_url'])

        # 3. Permissions
        self.call('bob', 'delete', f'queries/{pk}/', status=404)
        self.call('ann', 'post', f'queries/{pk}/answer/', {'response': 'x'}, 403)

        # 4. Teacher answers the question
        self.call('prof', 'post', f'queries/{pk}/answer/', {'response': 'A'})
        ann_state_after = self.state('ann')
        self.assertEqual(ann_state_after['queries'][0]['answeredBy'], 'Prof')

        # 5. Student receives notification on notification board
        reply_note = next(n for n in ann_state_after['notifications'] if n['notification_type'] == 'teacher_reply')
        self.assertEqual(reply_note['tag'], 'Queries')
        self.assertIn("Prof answered 'Q'", reply_note['text'])
        self.assertIn('/portal/queries/', reply_note['action_url'])

        # 6. Student edits question
        self.call('ann', 'patch', f'queries/{pk}/', {'title': 'Q2', 'details': 'D', 'teacher': 'prof@example.com'})
        self.assertFalse(self.state('ann')['queries'][0]['answered'])
        self.assertEqual(self.state('ann')['queries'][0]['title'], 'Q2')

    def test_topic_upload_keeps_selections(self):
        self.call('ann', 'post', 'topics/select/', {'case': 'H1'})
        upload = self.file('t.csv', b'Case,Title,Status\nH1,"Renamed, topic",Available\nZ1,New,\n')
        self.call('ann', 'post', 'topics/upload/', {'file': self.file()}, 403, form=True)
        self.call('prof', 'post', 'topics/upload/', {'file': upload}, form=True)
        topic = Topic.objects.get(case_code='H1')
        self.assertEqual((topic.title, topic.status), ('Renamed, topic', 'selected'))
        self.assertTrue(Topic.objects.filter(case_code='Z1').exists())

    def test_topic_upload_pdf(self):
        import io
        from reportlab.lib.pagesizes import letter
        from reportlab.platypus import SimpleDocTemplate, Table
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=letter)
        table_data = [
            ['Case', 'Title', 'Domain', 'Level'],
            ['PDF1', 'AI Diagnostics using Vision Transformers', 'Healthcare', 'High'],
            ['PDF2', 'Climate Modeling for Wildfire Prevention', 'Climate', 'Moderate'],
        ]
        doc.build([Table(table_data)])
        pdf_bytes = buf.getvalue()

        pdf_upload = SimpleUploadedFile('topics.pdf', pdf_bytes, content_type='application/pdf')
        self.call('ann', 'post', 'topics/upload/', {'file': pdf_upload}, 403, form=True)

        pdf_upload = SimpleUploadedFile('topics.pdf', pdf_bytes, content_type='application/pdf')
        self.call('prof', 'post', 'topics/upload/', {'file': pdf_upload}, form=True)
        self.assertTrue(Topic.objects.filter(case_code='PDF1', title='AI Diagnostics using Vision Transformers').exists())
        self.assertTrue(Topic.objects.filter(case_code='PDF2', title='Climate Modeling for Wildfire Prevention').exists())

        corrupt_pdf = SimpleUploadedFile('corrupt.pdf', b'%PDF-1.4\ncorrupt content without xref\n', content_type='application/pdf')
        self.call('prof', 'post', 'topics/upload/', {'file': corrupt_pdf}, 400, form=True)

    def test_profile_update_and_delete_hands_over_team(self):
        team = self.team()
        self.call('ann', 'post', 'topics/select/', {'case': 'H1'})
        self.call('ann', 'post', 'projects/', {'title': 'T', 'progress': 'not_started', 'team_id': team.id}, form=True)
        self.call('ann', 'post', 'profile/', {'name': 'Anna', 'department': 'IT', 'section': '2'}, form=True)
        self.assertEqual(self.state('ann')['account']['department'], 'IT')
        self.call('ann', 'delete', 'profile/')
        self.call('ann', 'get', 'state/', status=401)
        team.refresh_from_db()
        self.assertEqual(team.leader.email, 'bob@example.com')
        self.assertEqual(Project.objects.get().owner.email, 'bob@example.com')
        self.assertEqual(Topic.objects.get(case_code='H1').status, 'available')

    def test_bad_input_is_rejected_not_crashed(self):
        self.call('ann', 'post', 'topics/select/', {'case': 5}, 400)
        self.call('ann', 'post', 'queries/', {'title': ['x']}, 400)
        self.call('ann', 'post', 'projects/', {'title': 'T', 'progress': 'x'}, 400, form=True)
        self.call('ann', 'post', 'projects/', {'title': 'T', 'progress': 'completed'}, 400, form=True)
        self.call('prof', 'post', 'topics/upload/', {'file': self.file('x.csv', b'\xff\xfe\x00')}, 400, form=True)

    def test_teacher_students_workspace_api(self):
        self.team()  # ann leads Alpha, bob is member, cat has no team
        # Student cannot call students endpoint
        self.call('ann', 'get', 'students/', status=403)
        # Teacher can call students endpoint
        resp = self.call('prof', 'get', 'students/')
        data = resp.json()
        self.assertTrue(data['success'])
        students = data['students']
        self.assertEqual(len(students), 3)  # ann, bob, cat
        student_map = {s['email']: s for s in students}
        
        # ann is leader of Alpha
        self.assertTrue(student_map['ann@example.com']['hasTeam'])
        self.assertEqual(len(student_map['ann@example.com']['teams']), 1)
        self.assertEqual(student_map['ann@example.com']['teams'][0]['name'], 'Alpha')
        self.assertTrue(student_map['ann@example.com']['teams'][0]['isLeader'])
        self.assertEqual(student_map['ann@example.com']['teams'][0]['role'], 'Team Leader')
        self.assertEqual(len(student_map['ann@example.com']['teams'][0]['teammates']), 1)
        self.assertEqual(student_map['ann@example.com']['teams'][0]['teammates'][0]['email'], 'bob@example.com')

        # bob is member of Alpha
        self.assertTrue(student_map['bob@example.com']['hasTeam'])
        self.assertFalse(student_map['bob@example.com']['teams'][0]['isLeader'])
        self.assertEqual(student_map['bob@example.com']['teams'][0]['role'], 'Team Member')
        self.assertEqual(student_map['bob@example.com']['teams'][0]['teammates'][0]['email'], 'ann@example.com')

        # cat has no team
        self.assertFalse(student_map['cat@example.com']['hasTeam'])
        self.assertEqual(student_map['cat@example.com']['teams'], [])

        # Teacher state also includes students
        teacher_state = self.state('prof')
        self.assertIn('students', teacher_state)
        self.assertEqual(len(teacher_state['students']), 3)
        self.assertIn('teamsDirectory', teacher_state)
        self.assertIn('unassignedStudents', teacher_state)

        # Check teams_directory in API response
        self.assertIn('teams_directory', data)
        self.assertEqual(len(data['teams_directory']), 1)
        team_entry = data['teams_directory'][0]
        self.assertEqual(team_entry['name'], 'Alpha')
        self.assertEqual(team_entry['members'][0]['email'], 'ann@example.com')
        self.assertTrue(team_entry['members'][0]['isLeader'])
        self.assertEqual(team_entry['members'][0]['number'], 1)
        self.assertEqual(team_entry['members'][1]['email'], 'bob@example.com')
        self.assertFalse(team_entry['members'][1]['isLeader'])
        self.assertEqual(team_entry['members'][1]['number'], 2)

        # Check unassigned_students in API response
        self.assertIn('unassigned_students', data)
        self.assertEqual(len(data['unassigned_students']), 1)
        self.assertEqual(data['unassigned_students'][0]['email'], 'cat@example.com')

        # Check stats
        self.assertIn('stats', data)
        self.assertEqual(data['stats']['totalStudents'], 3)
        self.assertEqual(data['stats']['inTeams'], 2)
        self.assertEqual(data['stats']['withoutTeam'], 1)
        self.assertEqual(data['stats']['activeTeams'], 1)

        # Check filtering query params
        no_team_resp = self.call('prof', 'get', 'students/?team=no_team')
        self.assertEqual(len(no_team_resp.json()['teams_directory']), 0)
        self.assertEqual(len(no_team_resp.json()['unassigned_students']), 1)

        in_team_resp = self.call('prof', 'get', 'students/?team=in_team')
        self.assertEqual(len(in_team_resp.json()['teams_directory']), 1)
        self.assertEqual(len(in_team_resp.json()['unassigned_students']), 0)

        # Check student detail endpoint
        ann_user = self.users['ann'][0]
        detail_resp = self.call('prof', 'get', f'students/{ann_user.id}/')
        detail_data = detail_resp.json()
        self.assertTrue(detail_data['success'])
        self.assertEqual(detail_data['student']['email'], 'ann@example.com')
        self.assertTrue(detail_data['student']['hasTeam'])
        self.assertEqual(detail_data['student']['teams'][0]['name'], 'Alpha')

    def test_chat_notifications_and_unread_indications(self):
        ann = self.users['ann'][0]
        bob = self.users['bob'][0]

        # Initial state: 0 unread
        bob_state = self.state('bob')
        self.assertEqual(bob_state['chatUnread']['total'], 0)
        self.assertEqual(bob_state['chatUnread']['totalDirect'], 0)

        # 1. Ann sends direct message to Bob
        self.call('ann', 'post', f'chat/direct/{bob.id}/', {'message': 'Hey Bob!'}, form=True)

        # Check Bob's state has unread notification and count
        bob_state = self.state('bob')
        self.assertEqual(bob_state['chatUnread']['totalDirect'], 1)
        self.assertEqual(bob_state['chatUnread']['direct'][ann.email], 1)
        self.assertEqual(bob_state.get('unreadChat'), 1)
        self.assertEqual(bob_state.get('unreadPerPeer', {}).get(ann.email), 1)
        self.assertGreaterEqual(bob_state['unread'], 1)

        # Check Bob's notification board has the chat message notification
        chat_notes = [n for n in bob_state['notifications'] if n['notification_type'] == 'message']
        self.assertTrue(len(chat_notes) >= 1)
        self.assertEqual(chat_notes[0]['tag'], 'Chat')
        self.assertIn('Hey Bob!', chat_notes[0]['text'])

        # 2. Check /portal/chat/unread/ endpoint
        unread_resp = self.call('bob', 'get', 'chat/unread/').json()
        self.assertEqual(unread_resp['chatUnread']['totalDirect'], 1)
        self.assertEqual(unread_resp['chatUnread']['direct'][ann.email], 1)

        # 3. Ann sends second direct message to Bob
        self.call('ann', 'post', f'chat/direct/{bob.id}/', {'message': 'Are you there?'}, form=True)
        bob_state = self.state('bob')
        self.assertEqual(bob_state['chatUnread']['totalDirect'], 2)
        self.assertEqual(bob_state['chatUnread']['direct'][ann.email], 2)

        # 4. Bob reads direct chat
        read_res = self.call('bob', 'get', f'chat/direct/{ann.id}/').json()
        self.assertEqual(read_res['chatUnread']['totalDirect'], 0)
        bob_state_after = self.state('bob')
        self.assertEqual(bob_state_after['chatUnread']['totalDirect'], 0)
        # The notification should now be marked is_read=True
        chat_note = next(n for n in bob_state_after['notifications'] if n['notification_type'] == 'message')
        self.assertTrue(chat_note['is_read'])

        # 5. Team chat notifications: Bob sends message in team
        team = self.team()
        self.call('bob', 'post', f'chat/team/{team.id}/', {'message': 'Team meeting now!'}, form=True)

        # Ann should receive unread team chat indication
        ann_state = self.state('ann')
        self.assertEqual(ann_state['chatUnread']['totalTeam'], 1)
        self.assertEqual(ann_state['chatUnread']['teams'][str(team.id)], 1)
        team_notes = [n for n in ann_state['notifications'] if n['notification_type'] == 'team_message']
        self.assertTrue(len(team_notes) >= 1)
        self.assertIn(team_notes[0]['tag'], ('Team chat', 'Team Chat'))
        self.assertIn('Team meeting now!', team_notes[0]['text'])

        # 6. Ann reads team chat
        team_read_res = self.call('ann', 'get', f'chat/team/{team.id}/').json()
        self.assertEqual(team_read_res['chatUnread']['totalTeam'], 0)
        ann_state_after = self.state('ann')
        self.assertEqual(ann_state_after['chatUnread']['totalTeam'], 0)
        team_note = next(n for n in ann_state_after['notifications'] if n['notification_type'] == 'team_message')
        self.assertTrue(team_note['is_read'])



    def test_automatic_project_status_and_progress_lifecycle(self):
        # 1. Project without file starts at not_started
        self.call('ann', 'post', 'topics/select/', {'case': 'H1'})
        pk = self.state('ann')['projects'][0]['id']
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'not_started')

        # 2. Cannot manually set progress without an uploaded file
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'in_progress'}, 400)
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'completed'}, 400)
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'not_started')

        # 3. Uploading a file automatically transitions progress to in_progress
        self.call('ann', 'post', f'projects/{pk}/file/', {'file': self.file()}, form=True)
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'in_progress')

        # 4. Student can manually mark it completed once a file exists
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'completed'})
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'completed')

        # 5. Student can switch it back to in_progress
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'in_progress'})
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'in_progress')

        # 6. Cannot manually mark not_started while file is still attached
        self.call('ann', 'post', f'projects/{pk}/progress/', {'progress': 'not_started'}, 400)

        # 7. Removing the file automatically resets progress to not_started
        self.call('ann', 'delete', f'projects/{pk}/file/')
        self.assertEqual(self.state('ann')['projects'][0]['progress'], 'not_started')

    def test_teacher_activity_api_and_workspace(self):
        # 1. Student cannot access teacher activity
        self.call('ann', 'get', 'teacher/activity/', status=403)

        # 2. Student asks a question and submits a project
        self.call('ann', 'post', 'queries/', {'title': 'Activity test query', 'details': 'Query details'})
        self.call('ann', 'post', 'topics/select/', {'case': 'H1'})
        pk = self.state('ann')['projects'][0]['id']
        self.call('ann', 'post', f'projects/{pk}/file/', {'file': self.file()}, form=True)

        # 3. Teacher state contains teacherActivity
        prof_state = self.state('prof')
        self.assertIn('teacherActivity', prof_state)
        self.assertIsNotNone(prof_state['teacherActivity'])
        self.assertIn('counts', prof_state['teacherActivity'])

        # 4. Teacher calls teacher/activity/ endpoint
        res = self.call('prof', 'get', 'teacher/activity/').json()
        self.assertTrue(res['success'])
        self.assertEqual(res['title'], 'Teacher activity')
        self.assertIn('counts', res)
        self.assertGreaterEqual(len(res['activities']), 1)

        # 5. Filter tests
        q_res = self.call('prof', 'get', 'teacher/activity/?type=questions').json()
        self.assertTrue(q_res['success'])
        for item in q_res['activities']:
            self.assertEqual(item['type'], 'question')

        sub_res = self.call('prof', 'get', 'teacher/activity/?type=submissions').json()
        self.assertTrue(sub_res['success'])
        for item in sub_res['activities']:
            self.assertEqual(item['type'], 'submission')

        # 6. Mark read / close endpoints
        close_res = self.call('prof', 'post', 'teacher/activity/close/', {})
        self.assertEqual(close_res.status_code, 200)


class _Quiet:
    def write(self, *args):
        pass
