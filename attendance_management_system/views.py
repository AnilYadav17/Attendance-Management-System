from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import login, logout, authenticate
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib import messages
from django.http import JsonResponse, HttpResponse, HttpResponseForbidden
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from .models import User, Student, Teacher, Batch, Subject, AttendanceSession, AttendanceRecord, TimetableSlot, Syllabus
import json
import csv
import uuid
from django.core import signing
import time
import math
from functools import wraps

def role_required(*roles):
    """
    Custom decorator to check user roles and return 403 if unauthorized.
    """
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect('login')
            
            user_roles = []
            if request.user.is_superuser: user_roles.append('admin')
            if getattr(request.user, 'is_teacher', False): user_roles.append('teacher')
            if getattr(request.user, 'is_student', False): user_roles.append('student')
            
            if any(role in roles for role in user_roles):
                return view_func(request, *args, **kwargs)
            
            raise PermissionDenied
        return _wrapped_view
    return decorator

# --- Helper Functions ---

def calculate_distance(lat1, lon1, lat2, lon2):
    """Calculate the distance in meters between two points on Earth."""
    if None in [lat1, lon1, lat2, lon2]:
        return None
        
    R = 6371000  # Earth radius in meters
    phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
    dphi = math.radians(float(lat2) - float(lat1))
    dlambda = math.radians(float(lon2) - float(lon1))
    
    a = math.sin(dphi / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c

def log_action(user, action, details=""):
    """Record an action in the AuditLog."""
    try:
        from .models import AuditLog
        AuditLog.objects.create(user=user, action=action, details=details)
    except Exception as e:
        print(f"Error logging action: {e}")

# --- Helper Functions ---

def is_admin(user):
    return user.is_superuser

def is_teacher(user):
    return user.is_teacher

def is_student(user):
    return user.is_student

# --- Authentication Views ---

def index_view(request):
    if request.user.is_authenticated:
        if request.user.is_superuser:
            return redirect('admin_dashboard')
        elif request.user.is_teacher:
            return redirect('teacher_dashboard')
        elif request.user.is_student:
            return redirect('student_dashboard')
    return render(request, 'index.html')

def login_view(request):
    if request.user.is_authenticated:
        return redirect('index') # Let index handle the redirect based on role

    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            log_action(user, "User Login", f"Logged in from {request.META.get('REMOTE_ADDR')}")
            return redirect('index')
        else:
            messages.error(request, 'Invalid username or password')
    return render(request, 'login.html')

def logout_view(request):
    logout(request)
    return redirect('index')

@login_required
def profile(request):
    user = request.user
    
    if request.method == 'POST':
        user.first_name = request.POST.get('first_name')
        user.last_name = request.POST.get('last_name')
        user.email = request.POST.get('email')
        user.save()
        messages.success(request, 'Profile updated successfully')
        return redirect('profile')
        
    context = {'user': user}
    
    # Enriched stats for a professional/realistic profile view
    if user.is_superuser:
        context['stats'] = {
            'total_students': User.objects.filter(is_student=True).count(),
            'total_teachers': User.objects.filter(is_teacher=True).count(),
            'active_sessions': AttendanceSession.objects.filter(is_active=True).count(),
            'total_batches': Batch.objects.count()
        }
    elif getattr(user, 'is_teacher', False) and hasattr(user, 'teacher_profile'):
        teacher = user.teacher_profile
        context['stats'] = {
            'total_subjects': teacher.subjects.count(),
            'total_sessions': AttendanceSession.objects.filter(teacher=teacher).count(),
            'completed_sessions': AttendanceSession.objects.filter(teacher=teacher, is_active=False).count(),
        }
    elif getattr(user, 'is_student', False) and hasattr(user, 'student_profile'):
        student = user.student_profile
        total_attendance = AttendanceRecord.objects.filter(student=student).count()
        if student.batch:
            total_sessions = AttendanceSession.objects.filter(
                batch=student.batch,
                is_active=False
            ).count()
            attendance_percentage = round((total_attendance / total_sessions) * 100, 1) if total_sessions > 0 else 0.0
        else:
            attendance_percentage = 0.0
            
        context['stats'] = {
            'total_attendance': total_attendance,
            'attendance_percentage': attendance_percentage,
            'batch_name': student.batch.name if student.batch else 'Unassigned',
            'roll_number': student.roll_number if student.roll_number else 'N/A'
        }
        
    return render(request, 'profile.html', context)

def register_view(request):
    batches = Batch.objects.all()
    
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        first_name = request.POST.get('first_name')
        last_name = request.POST.get('last_name')
        email = request.POST.get('email')
        roll_number = request.POST.get('roll_number')
        batch_id = request.POST.get('batch')
        
        # Basic Validation
        if User.objects.filter(username=username).exists():
            messages.error(request, 'Username already exists')
            return render(request, 'register.html', {'batches': batches})
            
        if Student.objects.filter(roll_number=roll_number).exists():
            messages.error(request, 'Roll number already registered')
            return render(request, 'register.html', {'batches': batches})
            
        if not batch_id:
            messages.error(request, 'Please select a batch')
            return render(request, 'register.html', {'batches': batches})
            
        try:
            # Create User
            user = User.objects.create_user(
                username=username,
                password=password,
                first_name=first_name,
                last_name=last_name,
                email=email,
                is_student=True
            )
            
            # Create Student Profile
            batch = get_object_or_404(Batch, id=batch_id)
            Student.objects.create(
                user=user,
                roll_number=roll_number,
                batch=batch
            )
            
            messages.success(request, 'Registration successful! Please login.')
            log_action(user, "Student Registration", f"Student {username} (Roll: {roll_number}) registered via portal.")
            return redirect('login')
            
        except Exception as e:
            messages.error(request, f'Registration failed: {str(e)}')
            
    return render(request, 'register.html', {'batches': batches})

# --- Admin Views ---

@login_required
@role_required('admin')
def admin_dashboard(request):
    total_students = Student.objects.count()
    total_teachers = Teacher.objects.count()
    total_sessions = AttendanceSession.objects.count()
    recent_sessions = AttendanceSession.objects.select_related(
        'teacher__user', 'subject', 'batch'
    ).order_by('-start_time')[:10]

    from datetime import timedelta
    today = timezone.now().date()
    last_7_days = [today - timedelta(days=i) for i in range(6, -1, -1)]
    chart_labels = [day.strftime('%a') for day in last_7_days]
    chart_data = [
        AttendanceRecord.objects.filter(timestamp__date=day).count()
        for day in last_7_days
    ]

    context = {
        'total_students': total_students,
        'total_teachers': total_teachers,
        'total_sessions': total_sessions,
        'recent_sessions': recent_sessions,
        'chart_labels': chart_labels,
        'chart_data': chart_data,
    }
    return render(request, 'admin/admin_dashboard.html', context)

@login_required
@role_required('admin')
def manage_users(request):
    if request.method == 'POST':
        action = request.POST.get('action')
        
        if action == 'add_teacher':
            username = request.POST.get('username')
            password = request.POST.get('password')
            first_name = request.POST.get('first_name')
            last_name = request.POST.get('last_name')
            email = request.POST.get('email')
            
            if User.objects.filter(username=username).exists():
                messages.error(request, 'Username already exists')
            else:
                user = User.objects.create_user(username=username, password=password, first_name=first_name, last_name=last_name, email=email, is_teacher=True)
                Teacher.objects.create(user=user)
                log_action(request.user, "Manage Users: Add Teacher", f"Added teacher {username}")
                messages.success(request, 'Teacher added successfully')
                
        elif action == 'add_student':
            username = request.POST.get('username')
            password = request.POST.get('password')
            first_name = request.POST.get('first_name')
            last_name = request.POST.get('last_name')
            email = request.POST.get('email')
            roll_number = request.POST.get('roll_number')
            batch_id = request.POST.get('batch')
            
            if User.objects.filter(username=username).exists():
                messages.error(request, 'Username already exists')
            elif Student.objects.filter(roll_number=roll_number).exists():
                messages.error(request, 'Roll number already exists')
            else:
                user = User.objects.create_user(username=username, password=password, first_name=first_name, last_name=last_name, email=email, is_student=True)
                batch = Batch.objects.get(id=batch_id) if batch_id else None
                Student.objects.create(user=user, roll_number=roll_number, batch=batch)
                log_action(request.user, "Manage Users: Add Student", f"Added student {username} to batch {batch.name if batch else 'N/A'}")
                messages.success(request, 'Student added successfully')

        elif action == 'delete_user':
            user_id = request.POST.get('user_id')
            try:
                user = User.objects.get(id=user_id)
                username = user.username
                user.delete()
                log_action(request.user, "Manage Users: Delete User", f"Deleted user {username}")
                messages.success(request, 'User deleted successfully')
            except User.DoesNotExist:
                messages.error(request, 'User not found')
                
        return redirect('manage_users')

    students = Student.objects.select_related('user', 'batch').all()
    teachers = Teacher.objects.select_related('user').prefetch_related('subjects').all()
    batches = Batch.objects.all()
    
    return render(request, 'admin/manage_users.html', {
        'students': students, 
        'teachers': teachers,
        'batches': batches
    })

@login_required
@role_required('admin')
def edit_user(request, user_id):
    user_to_edit = get_object_or_404(User, id=user_id)
    
    if request.method == 'POST':
        user_to_edit.first_name = request.POST.get('first_name')
        user_to_edit.last_name = request.POST.get('last_name')
        user_to_edit.email = request.POST.get('email')
        user_to_edit.save()
        
        if user_to_edit.is_student:
            student_profile = user_to_edit.student_profile
            student_profile.roll_number = request.POST.get('roll_number')
            batch_id = request.POST.get('batch')
            if batch_id:
                student_profile.batch = get_object_or_404(Batch, id=batch_id)
            else:
                student_profile.batch = None
            student_profile.save()
            
        if user_to_edit.is_teacher:
            teacher_profile = user_to_edit.teacher_profile
            subject_ids = request.POST.getlist('subjects')
            teacher_profile.subjects.set(Subject.objects.filter(id__in=subject_ids))
            teacher_profile.save()
            
        messages.success(request, 'User updated successfully')
        return redirect('manage_users')
        
    batches = Batch.objects.all()
    subjects = Subject.objects.select_related('batch').all()
    return render(request, 'admin/edit_user.html', {
        'target_user': user_to_edit, 
        'batches': batches,
        'subjects': subjects
    })

@login_required
@role_required('admin')
def manage_attendance(request):
    sessions = AttendanceSession.objects.select_related(
        'teacher__user', 'subject', 'batch'
    ).prefetch_related(
        'records__student__user'
    ).order_by('-start_time')
    return render(request, 'admin/manage_attendance.html', {'sessions': sessions})

@login_required
@role_required('admin')
def delete_attendance_record(request, record_id):
    if request.method == 'POST':
        record = get_object_or_404(AttendanceRecord, id=record_id)
        record.delete()
        messages.success(request, 'Attendance record deleted')
    return redirect(request.META.get('HTTP_REFERER', 'admin_dashboard'))

@login_required
@role_required('admin')
def manage_batches(request):
    if request.method == 'POST':
        if 'delete' in request.POST:
            batch_id = request.POST.get('batch_id')
            Batch.objects.get(id=batch_id).delete()
            messages.success(request, 'Batch deleted')
        else:
            name = request.POST.get('name')
            year = request.POST.get('year')
            # Check for exact duplicate (name AND year)
            if Batch.objects.filter(name=name, year=year).exists():
                messages.error(request, 'Batch with this name and year already exists')
            else:
                Batch.objects.create(name=name, year=year)
                messages.success(request, 'Batch created successfully')
        return redirect('manage_batches')
        
    from django.db.models import Count
    batches = Batch.objects.annotate(student_count=Count('students')).order_by('-year', 'name')
    return render(request, 'admin/manage_batches.html', {'batches': batches})

@login_required
@role_required('admin')
def edit_batch(request, batch_id):
    batch = get_object_or_404(Batch, id=batch_id)
    
    if request.method == 'POST':
        name = request.POST.get('name')
        year = request.POST.get('year')
        
        # Check for duplicates excluding current batch (name AND year combination)
        if Batch.objects.filter(name=name, year=year).exclude(id=batch_id).exists():
            messages.error(request, 'Batch with this name and year already exists')
        else:
            batch.name = name
            batch.year = year
            batch.save()
            messages.success(request, 'Batch updated successfully')
            return redirect('manage_batches')
            
    return render(request, 'admin/edit_batch.html', {'batch': batch})

def is_teacher_or_admin(user):
    return user.is_superuser or user.is_teacher

@login_required
@role_required('teacher', 'admin')
def manage_subjects(request):
    if request.method == 'POST':
        if 'delete' in request.POST:
            subject_id = request.POST.get('subject_id')
            subject = get_object_or_404(Subject, id=subject_id)
            
            # Admin can delete any, Teacher only their own
            if request.user.is_superuser:
                subject.delete()
                messages.success(request, 'Subject deleted')
            elif request.user.teacher_profile in subject.teachers.all():
                subject.delete()
                messages.success(request, 'Subject deleted')
            else:
                messages.error(request, 'You can only delete your own subjects')
        else:
            name = request.POST.get('name')
            code = request.POST.get('code')
            batch_id = request.POST.get('batch')
            
            if Subject.objects.filter(code=code).exists():
                messages.error(request, 'Subject code already exists')
            else:
                batch = get_object_or_404(Batch, id=batch_id)
                subject = Subject.objects.create(name=name, code=code, batch=batch)
                
                # If teacher created, assign to them
                if not request.user.is_superuser:
                    subject.teachers.add(request.user.teacher_profile)
                    
                messages.success(request, 'Subject created successfully')
        return redirect('manage_subjects')
        
    if request.user.is_superuser:
        subjects = Subject.objects.select_related('batch').all()
    else:
        subjects = Subject.objects.filter(teachers=request.user.teacher_profile).select_related('batch')
        
    batches = Batch.objects.all()
    return render(request, 'teacher/manage_subjects.html', {'subjects': subjects, 'batches': batches})

@login_required
@user_passes_test(is_teacher_or_admin)
def edit_subject(request, subject_id):
    subject = get_object_or_404(Subject, id=subject_id)
    
    # Permission check
    if not request.user.is_superuser and request.user.teacher_profile not in subject.teachers.all():
        messages.error(request, 'You can only edit your own subjects')
        return redirect('manage_subjects')
    
    if request.method == 'POST':
        name = request.POST.get('name')
        code = request.POST.get('code')
        batch_id = request.POST.get('batch')
        
        # Check for duplicates excluding current subject
        if Subject.objects.filter(code=code).exclude(id=subject_id).exists():
            messages.error(request, 'Subject code already exists')
        else:
            subject.name = name
            subject.code = code
            subject.batch = get_object_or_404(Batch, id=batch_id)
            subject.save()
            messages.success(request, 'Subject updated successfully')
            return redirect('manage_subjects')
            
    batches = Batch.objects.all()
    return render(request, 'teacher/edit_subject.html', {'subject': subject, 'batches': batches})

@login_required
@role_required('admin')
def export_reports(request):
    if request.method == 'POST':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="attendance_report.csv"'
        
        writer = csv.writer(response)
        writer.writerow(['Date', 'Session ID', 'Teacher', 'Subject', 'Batch', 'Student', 'Status'])
        
        records = AttendanceRecord.objects.select_related('session', 'student', 'session__teacher', 'session__subject', 'session__batch').all()
        
        for record in records:
            writer.writerow([
                record.timestamp,
                record.session.session_id,
                record.session.teacher.user.get_full_name(),
                record.session.subject.name,
                record.session.batch.name,
                record.student.user.get_full_name(),
                record.status
            ])
        return response
    return render(request, 'admin/export_reports.html')

@login_required
@role_required('admin')
def admin_attendance_report(request):
    sessions = AttendanceSession.objects.select_related('teacher', 'subject', 'batch').order_by('-start_time')
    batches = Batch.objects.all()
    subjects = Subject.objects.all()
    
    # Filters
    batch_id = request.GET.get('batch')
    subject_id = request.GET.get('subject')
    date_str = request.GET.get('date')
    
    records = AttendanceRecord.objects.select_related('session', 'student__user', 'session__teacher__user', 'session__subject', 'session__batch').all().order_by('-timestamp')
    
    if batch_id:
        records = records.filter(session__batch_id=batch_id)
    if subject_id:
        records = records.filter(session__subject_id=subject_id)
    if date_str:
        records = records.filter(timestamp__date=date_str)
        
    context = {
        'records': records,
        'batches': batches,
        'subjects': subjects,
    }
    return render(request, 'admin/admin_attendance_report.html', context)

# --- Teacher Views ---

@login_required
@role_required('admin')
def admin_audit_logs(request):
    logs = AuditLog.objects.select_related('user').all().order_by('-timestamp')[:500] # Limit for speed
    return render(request, 'admin/audit_logs.html', {'logs': logs})

@login_required
@role_required('teacher')
def teacher_dashboard(request):
    teacher = request.user.teacher_profile
    active_sessions = AttendanceSession.objects.filter(teacher=teacher, is_active=True).select_related('subject', 'batch')
    past_sessions = AttendanceSession.objects.filter(teacher=teacher, is_active=False).select_related('subject', 'batch').order_by('-start_time')[:5]
    
    # Calculate recent attendance trend for chart
    from datetime import timedelta
    today = timezone.now().date()
    last_7_days = [today - timedelta(days=i) for i in range(6, -1, -1)]
    
    chart_labels = [day.strftime('%a') for day in last_7_days]
    chart_data = []
    
    # Calculate attendance for teacher's sessions only
    for day in last_7_days:
        count = AttendanceRecord.objects.filter(
            session__teacher=teacher,
            timestamp__date=day
        ).count()
        chart_data.append(count)

    # Average attendance rate: one query with prefetch (no N+1)
    completed_sessions = list(AttendanceSession.objects.filter(
        teacher=teacher, is_active=False
    ).prefetch_related('batch__students', 'records'))
    total_teacher_sessions = len(completed_sessions)
    overall_attendance_rate = 0
    if total_teacher_sessions > 0:
        total_possible = sum(len(s.batch.students.all()) for s in completed_sessions)
        actual = sum(len(s.records.all()) for s in completed_sessions)
        if total_possible > 0:
            overall_attendance_rate = round((actual / total_possible) * 100, 1)
        else:
            overall_attendance_rate = 0

    return render(request, 'teacher/teacher_dashboard.html', {
        'active_sessions': active_sessions,
        'past_sessions': past_sessions,
        'chart_labels': chart_labels,
        'chart_data': chart_data,
        'overall_attendance_rate': overall_attendance_rate,
        'total_teacher_sessions': total_teacher_sessions
    })

@login_required
@role_required('teacher')
def create_session(request):
    teacher = request.user.teacher_profile
    if request.method == 'POST':
        subject_id = request.POST.get('subject')
        batch_id = request.POST.get('batch')
        subject = get_object_or_404(Subject, id=subject_id)
        batch = get_object_or_404(Batch, id=batch_id)
        # Real-world: session must be for a subject this teacher teaches, and subject must belong to the selected batch
        if subject not in teacher.subjects.all():
            messages.error(request, 'You can only create sessions for subjects you teach.')
            subjects = teacher.subjects.all()
            batches = Batch.objects.filter(subjects__in=subjects).distinct().order_by('-year', 'name')
            return render(request, 'teacher/create_session.html', {'subjects': subjects, 'batches': batches})
        if subject.batch != batch:
            messages.error(request, 'Selected subject does not belong to the selected batch.')
            subjects = teacher.subjects.all()
            batches = Batch.objects.filter(subjects__in=subjects).distinct().order_by('-year', 'name')
            return render(request, 'teacher/create_session.html', {'subjects': subjects, 'batches': batches})
        # Get GPS from form if available
        lat = request.POST.get('latitude')
        lon = request.POST.get('longitude')
        rad = request.POST.get('radius', 100)
        
        session = AttendanceSession.objects.create(
            teacher=teacher, 
            subject=subject, 
            batch=batch,
            latitude=lat if lat else None,
            longitude=lon if lon else None,
            radius=float(rad) if rad else 100.0
        )
        log_action(request.user, "Create Session", f"Created {subject.name} session for {batch.name} (GPS restricted: {bool(lat)})")
        return redirect('session_qr', session_id=session.session_id)
    # Only show subjects teacher teaches and batches that have those subjects
    subjects = teacher.subjects.all().select_related('batch')
    batches = Batch.objects.filter(subjects__in=subjects).distinct().order_by('-year', 'name')
    return render(request, 'teacher/create_session.html', {'subjects': subjects, 'batches': batches})

@login_required
@role_required('teacher')
def session_qr(request, session_id):
    session = get_object_or_404(AttendanceSession, session_id=session_id, teacher=request.user.teacher_profile)
    if request.method == 'POST' and 'end_session' in request.POST:
        session.is_active = False
        session.end_time = timezone.now()
        session.save()
        log_action(request.user, "End Session", f"Ended session for {session.subject.name}")
        return redirect('teacher_dashboard')
    return render(request, 'teacher/session_qr.html', {'session': session})

@login_required
@role_required('teacher')
def get_session_attendance(request, session_id):
    # AJAX endpoint for live updates
    session = get_object_or_404(AttendanceSession, session_id=session_id)
    records = session.records.select_related('student__user').all()
    data = [{'student': r.student.user.get_full_name(), 'timestamp': r.timestamp.strftime('%H:%M:%S')} for r in records]
    return JsonResponse({'attendance': data, 'count': len(data)})

@login_required
@role_required('teacher')
def manual_attendance(request, session_id):
    session = get_object_or_404(AttendanceSession, session_id=session_id, teacher=request.user.teacher_profile)
    
    if request.method == 'POST':
        action = request.POST.get('action')
        
        if action == 'mark':
            student_id = request.POST.get('student_id')
            student = get_object_or_404(Student, id=student_id)
            
            if student.batch != session.batch:
                messages.error(request, 'Student not in this batch')
            elif AttendanceRecord.objects.filter(session=session, student=student).exists():
                messages.info(request, 'Already marked present')
            else:
                AttendanceRecord.objects.create(session=session, student=student)
                messages.success(request, f'{student.user.get_full_name()} marked present')
                
        elif action == 'unmark':
            record_id = request.POST.get('record_id')
            record = get_object_or_404(AttendanceRecord, id=record_id, session=session)
            record.delete()
            messages.success(request, 'Attendance unmarked')
            
        return redirect('manual_attendance', session_id=session_id)
    
    # Get all students in the batch
    batch_students = Student.objects.filter(batch=session.batch).select_related('user')
    present_students = session.records.select_related('student__user').all()
    present_ids = set(present_students.values_list('student_id', flat=True))
    
    absent_students = [s for s in batch_students if s.id not in present_ids]
    
    return render(request, 'teacher/manual_attendance.html', {
        'session': session,
        'present_students': present_students,
        'absent_students': absent_students
    })

# --- Student Views ---

@login_required
@role_required('student')
def student_dashboard(request):
    student = request.user.student_profile
    
    # Get total attendance records
    total_attendance = AttendanceRecord.objects.filter(student=student).count()
    
    # Calculate attendance percentage
    # Get total sessions for student's batch
    if student.batch:
        total_sessions = AttendanceSession.objects.filter(
            batch=student.batch,
            is_active=False  # Only count completed sessions
        ).count()
        
        if total_sessions > 0:
            attendance_percentage = round((total_attendance / total_sessions) * 100, 1)
        else:
            attendance_percentage = 0
    else:
        attendance_percentage = 0
    
    # Calculate current streak (consecutive days with attendance)
    from datetime import timedelta
    current_streak = 0
    records = AttendanceRecord.objects.filter(student=student).order_by('-timestamp')
    
    if records.exists():
        records_list = list(records)
        unique_dates = sorted(list(set(r.timestamp.date() for r in records_list)), reverse=True)
        
        if unique_dates:
            expected_date = timezone.now().date()
            
            for record_date in unique_dates:
                if record_date == expected_date:
                    current_streak += 1
                    expected_date = record_date - timedelta(days=1)
                elif record_date == (expected_date - timedelta(days=1)):
                    current_streak += 1
                    expected_date = record_date - timedelta(days=1)
                else:
                    break
    
    # Calculate attendance for the last 7 days
    today = timezone.now().date()
    last_7_days = [today - timedelta(days=i) for i in range(6, -1, -1)]
    
    chart_labels = [day.strftime('%a') for day in last_7_days]
    chart_data = []
    
    for day in last_7_days:
        count = AttendanceRecord.objects.filter(
            student=student,
            timestamp__date=day
        ).count()
        chart_data.append(count)
    
    context = {
        'total_attendance': total_attendance,
        'attendance_percentage': attendance_percentage,
        'current_streak': current_streak,
        'chart_labels': chart_labels, # Passed as list, will be json_scripted in template
        'chart_data': chart_data,
    }
    
    return render(request, 'student/student_dashboard.html', context)

@login_required
@role_required('student')
def scan_qr(request):
    return render(request, 'student/scan_qr.html')

@login_required
@role_required('teacher')
def get_qr_data(request, session_id):
    session = get_object_or_404(AttendanceSession, session_id=session_id)
    if not session.is_active:
        return JsonResponse({'status': 'error', 'message': 'Session inactive'})
    
    data = {
        'session_id': str(session.session_id),
        'timestamp': time.time()
    }
    # Sign the data, valid for limited time (validated in mark_attendance)
    token = signing.dumps(data)
    return JsonResponse({'qr_data': token})

@login_required
@role_required('student')
def mark_attendance(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            token = data.get('token')
            
            try:
                # Decrypt and validate token
                # max_age=15 seconds: QR changes every 2s, but give some buffer for scanning/network
                payload = signing.loads(token, max_age=20)
                session_uuid_str = payload['session_id']
                session_uuid = uuid.UUID(session_uuid_str)
            except signing.SignatureExpired:
                 return JsonResponse({'status': 'error', 'message': 'QR Code expired. Scan faster!'})
            except signing.BadSignature:
                 return JsonResponse({'status': 'error', 'message': 'Invalid QR Code'})
            except (ValueError, KeyError):
                 return JsonResponse({'status': 'error', 'message': 'Invalid QR Data'})

            session = get_object_or_404(AttendanceSession, session_id=session_uuid)
            
            if not session.is_active:
                return JsonResponse({'status': 'error', 'message': 'Session has ended'})
            
            student = request.user.student_profile
            
            # Check if student belongs to the batch
            if student.batch != session.batch:
                return JsonResponse({'status': 'error', 'message': 'You are not in this batch'})
            
            # Check if already marked
            # GPS Validation
            student_lat = data.get('latitude')
            student_lon = data.get('longitude')
            
            if session.latitude and session.longitude:
                if not student_lat or not student_lon:
                    return JsonResponse({'status': 'error', 'message': 'Location access required for this session'}, status=400)
                
                distance = calculate_distance(session.latitude, session.longitude, student_lat, student_lon)
                if distance > session.radius:
                    log_action(request.user, "Fraud Attempt", f"Student tried to mark attendance from {distance:.1f}m away.")
                    return JsonResponse({
                        'status': 'error', 
                        'message': f'You are too far from the classroom ({distance:.1f}m away)'
                    }, status=403)

            if AttendanceRecord.objects.filter(session=session, student=student).exists():
                return JsonResponse({'status': 'info', 'message': 'Attendance already marked'})
            
            AttendanceRecord.objects.create(session=session, student=student)
            log_action(request.user, "Mark Attendance", f"Marked {student.user.get_full_name()} present for {session.subject.name}")
            
            return JsonResponse({'status': 'success', 'message': 'Attendance marked successfully'})
            
        except Exception as e:
            return JsonResponse({'status': 'error', 'message': str(e)})
            
    return JsonResponse({'status': 'error', 'message': 'Invalid request'})

@login_required
@role_required('student')
def attendance_history(request):
    student = request.user.student_profile
    records = AttendanceRecord.objects.filter(student=student).order_by('-timestamp')
    return render(request, 'student/attendance_history.html', {'records': records})


# --- Timetable & Syllabus (Admin upload; Faculty & Student view) ---

@login_required
@role_required('admin')
def admin_timetable(request):
    slots = TimetableSlot.objects.select_related('subject', 'batch', 'teacher__user').order_by('day_of_week', 'start_time')
    batches = Batch.objects.all()
    subjects = Subject.objects.all()
    teachers = Teacher.objects.select_related('user').all()
    if request.method == 'POST':
        if 'delete' in request.POST:
            slot_id = request.POST.get('slot_id')
            TimetableSlot.objects.filter(id=slot_id).delete()
            log_action(request.user, "Manage Timetable: Delete Slot", f"Removed slot ID {slot_id}")
            messages.success(request, 'Slot removed.')
        else:
            day = request.POST.get('day_of_week')
            start = request.POST.get('start_time')
            end = request.POST.get('end_time')
            subject_id = request.POST.get('subject')
            batch_id = request.POST.get('batch')
            teacher_id = request.POST.get('teacher')
            room = request.POST.get('room', '')
            if day and start and end and subject_id and batch_id and teacher_id:
                from django.db import IntegrityError
                try:
                    subject = get_object_or_404(Subject, id=subject_id)
                    batch = get_object_or_404(Batch, id=batch_id)
                    if subject.batch != batch:
                        messages.error(request, 'Selected subject does not belong to the selected batch.')
                    else:
                        TimetableSlot.objects.create(
                            day_of_week=int(day),
                            start_time=start,
                            end_time=end,
                            subject_id=subject_id,
                            batch_id=batch_id,
                            teacher_id=teacher_id,
                            room=room
                        )
                        log_action(request.user, "Manage Timetable: Add Slot", f"Added slot on day {day}")
                        messages.success(request, 'Timetable slot added.')
                except IntegrityError:
                    messages.error(request, 'A slot already exists for this batch at the selected day and time.')
        return redirect('admin_timetable')
    return render(request, 'admin/admin_timetable.html', {
        'slots': slots, 'batches': batches, 'subjects': subjects, 'teachers': teachers
    })


@login_required
@role_required('admin')
def admin_syllabus(request):
    syllabi = Syllabus.objects.select_related('subject', 'batch', 'uploaded_by').order_by('-uploaded_at')
    batches = Batch.objects.all()
    subjects = Subject.objects.all()
    if request.method == 'POST':
        if 'delete' in request.POST:
            s = get_object_or_404(Syllabus, id=request.POST.get('syllabus_id'))
            title = s.title or s.subject.name
            s.delete()
            log_action(request.user, "Manage Syllabus: Delete", f"Removed syllabus: {title}")
            messages.success(request, 'Syllabus removed.')
        else:
            subject_id = request.POST.get('subject')
            batch_id = request.POST.get('batch')
            title = request.POST.get('title', '')
            f = request.FILES.get('file')
            if subject_id and batch_id and f:
                subject = get_object_or_404(Subject, id=subject_id)
                batch = get_object_or_404(Batch, id=batch_id)
                if subject.batch != batch:
                    messages.error(request, 'Selected subject does not belong to the selected batch.')
                else:
                    Syllabus.objects.update_or_create(
                        subject_id=subject_id,
                        batch_id=batch_id,
                        defaults={
                            'title': title or None,
                            'file': f,
                            'uploaded_by': request.user
                        }
                    )
                    log_action(request.user, "Manage Syllabus: Upload", f"Uploaded syllabus for {subject_id}")
                    messages.success(request, 'Syllabus uploaded.')
        return redirect('admin_syllabus')
    return render(request, 'admin/admin_syllabus.html', {
        'syllabi': syllabi, 'batches': batches, 'subjects': subjects
    })


@login_required
@role_required('teacher')
def teacher_timetable(request):
    teacher = request.user.teacher_profile
    day = request.GET.get('day')
    slots = TimetableSlot.objects.filter(teacher=teacher).select_related('subject', 'batch').order_by('day_of_week', 'start_time')
    selected_day = None
    if day and day.isdigit() and 0 <= int(day) <= 5:
        selected_day = int(day)
        slots = slots.filter(day_of_week=selected_day)
    days = [{'num': i, 'name': d} for i, d in enumerate(['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'])]
    return render(request, 'teacher/teacher_timetable.html', {'slots': slots, 'days': days, 'selected_day': selected_day})


@login_required
@role_required('teacher')
def teacher_syllabus(request):
    teacher = request.user.teacher_profile
    subjects = teacher.subjects.all()
    syllabi = Syllabus.objects.filter(subject__in=subjects).select_related('subject', 'batch').order_by('subject__name')
    return render(request, 'teacher/teacher_syllabus.html', {'syllabi': syllabi})


@login_required
@role_required('student')
def student_timetable(request):
    student = request.user.student_profile
    if not student.batch:
        return render(request, 'student/student_timetable.html', {'slots': [], 'days': [], 'no_batch': True, 'selected_day': None})
    day = request.GET.get('day')
    slots = TimetableSlot.objects.filter(batch=student.batch).select_related('subject', 'teacher__user').order_by('day_of_week', 'start_time')
    selected_day = None
    if day and day.isdigit() and 0 <= int(day) <= 5:
        selected_day = int(day)
        slots = slots.filter(day_of_week=selected_day)
    days = [{'num': i, 'name': d} for i, d in enumerate(['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'])]
    return render(request, 'student/student_timetable.html', {'slots': slots, 'days': days, 'selected_day': selected_day})


@login_required
@role_required('student')
def student_syllabus(request):
    student = request.user.student_profile
    if not student.batch:
        return render(request, 'student/student_syllabus.html', {'syllabi': [], 'no_batch': True})
    syllabi = Syllabus.objects.filter(batch=student.batch).select_related('subject').order_by('subject__name')
    return render(request, 'student/student_syllabus.html', {'syllabi': syllabi})
