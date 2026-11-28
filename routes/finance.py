from flask import Blueprint, request, jsonify, session, render_template, redirect, url_for, flash, Response
from database.db import get_db_connection
import datetime

finance_bp = Blueprint('finance', __name__)

def normalize_period(p):
    """Normalize billing period string to YYYY-MM format."""
    if not p:
        return datetime.date.today().strftime('%Y-%m')
    p = str(p).strip()
    try:
        return datetime.datetime.strptime(p, '%Y-%m').strftime('%Y-%m')
    except ValueError:
        pass
    for fmt in ('%B %Y', '%b %Y', '%B, %Y', '%b, %Y'):
        try:
            return datetime.datetime.strptime(p, fmt).strftime('%Y-%m')
        except ValueError:
            pass
    return p

@finance_bp.route('/payments/check_paid', methods=['GET'])
def check_paid_students():
    if session.get('role') not in ('teacher', 'moderator', 'admin', 'superadmin'):
        return jsonify({'error': 'Unauthorized'}), 403

    class_id = request.args.get('class_id')
    period = normalize_period(request.args.get('period'))

    if not class_id:
        return jsonify({'paid_student_ids': [], 'paid_details': {}, 'count': 0})

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT p.student_id, p.amount, p.payment_date, p.period, u.name as student_name
                FROM payments p
                JOIN users u ON p.student_id = u.id
                WHERE p.class_id = %s AND p.period = %s
            """, (class_id, period))
            rows = cursor.fetchall()
            paid_student_ids = [r['student_id'] for r in rows]
            paid_details = {
                str(r['student_id']): {
                    'student_name': r['student_name'],
                    'amount': float(r['amount']),
                    'payment_date': r['payment_date'].isoformat() if hasattr(r['payment_date'], 'isoformat') else str(r['payment_date']),
                    'period': r['period']
                } for r in rows
            }
            return jsonify({
                'period': period,
                'paid_student_ids': paid_student_ids,
                'paid_details': paid_details,
                'count': len(paid_student_ids)
            })
    finally:
        conn.close()

@finance_bp.route('/payments/scan', methods=['POST'])
def scan_payment():
    # Teachers, Moderators, Admins, Superadmins can scan student QR to collect fee
    if session.get('role') not in ('teacher', 'moderator', 'admin', 'superadmin'):
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403

    data = request.get_json() or {}
    token = data.get('token')
    student_id = data.get('student_id')
    class_id = data.get('class_id')
    period = normalize_period(data.get('period'))
    payment_date = data.get('payment_date') or datetime.date.today().isoformat()

    if not class_id:
        return jsonify({'success': False, 'error': 'Course / class is required'}), 400

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            # Permissions: teacher must own class
            if session.get('role') == 'teacher':
                cursor.execute("SELECT 1 FROM classes WHERE id = %s AND teacher_id = %s", (class_id, session['user_id']))
                if not cursor.fetchone():
                    return jsonify({'success': False, 'error': 'Unauthorized for this class'}), 403

            # Identify student
            if token:
                cursor.execute("""
                    SELECT u.id as student_id, u.name, u.email 
                    FROM student_profiles sp 
                    JOIN users u ON sp.user_id = u.id 
                    WHERE sp.qr_code = %s
                """, (token.strip(),))
                student_row = cursor.fetchone()
                if not student_row:
                    return jsonify({'success': False, 'error': 'Invalid QR token: student not found'}), 400
                student_id = student_row['student_id']
                student_name = student_row['name']
                student_email = student_row['email']
            elif student_id:
                cursor.execute("SELECT id as student_id, name, email FROM users WHERE id = %s", (student_id,))
                student_row = cursor.fetchone()
                if not student_row:
                    return jsonify({'success': False, 'error': 'Student not found'}), 400
                student_name = student_row['name']
                student_email = student_row['email']
            else:
                return jsonify({'success': False, 'error': 'QR token or student ID required'}), 400

            # Verify enrollment in this class
            cursor.execute("SELECT 1 FROM enrollments WHERE class_id = %s AND student_id = %s", (class_id, student_id))
            if not cursor.fetchone():
                return jsonify({
                    'success': False, 
                    'error': f"{student_name} is not enrolled in this course.",
                    'student_name': student_name
                }), 400

            # Check duplicate payment for this period
            cursor.execute("""
                SELECT p.id, p.amount, p.payment_date, p.period
                FROM payments p
                WHERE p.class_id = %s AND p.student_id = %s AND p.period = %s
            """, (class_id, student_id, period))
            existing = cursor.fetchone()
            if existing:
                date_str = existing['payment_date'].isoformat() if hasattr(existing['payment_date'], 'isoformat') else str(existing['payment_date'])
                return jsonify({
                    'success': False,
                    'already_paid': True,
                    'error': f"Duplicate Blocked: {student_name} has already paid LKR {existing['amount']:,.2f} for {period} on {date_str}.",
                    'student': {
                        'id': student_id,
                        'name': student_name,
                        'email': student_email
                    },
                    'existing_payment': {
                        'id': existing['id'],
                        'amount': float(existing['amount']),
                        'payment_date': date_str,
                        'period': existing['period']
                    }
                }), 200

            # Fetch class fee
            cursor.execute("SELECT fee, subject FROM classes WHERE id = %s", (class_id,))
            class_row = cursor.fetchone()
            amount = class_row['fee'] if class_row else 0.0
            subject = class_row['subject'] if class_row else 'Tuition'

            # Record payment
            cursor.execute("""
                INSERT INTO payments (class_id, student_id, amount, payment_date, period)
                VALUES (%s, %s, %s, %s, %s)
            """, (class_id, student_id, amount, payment_date, period))
            conn.commit()
            payment_id = cursor.lastrowid

            return jsonify({
                'success': True,
                'payment_id': payment_id,
                'amount': float(amount),
                'period': period,
                'payment_date': payment_date,
                'subject': subject,
                'student': {
                    'id': student_id,
                    'name': student_name,
                    'email': student_email
                },
                'message': f"Tuition fee of LKR {amount:,.2f} successfully recorded for {student_name} ({period})."
            })
    except Exception as e:
        return jsonify({'success': False, 'error': f"Server error: {str(e)}"}), 500
    finally:
        conn.close()

@finance_bp.route('/payments/record', methods=['POST'])
def record_payment():
    # This endpoint is left for direct teacher submissions; prefer using /payments/manual for broader roles
    if session.get('role') != 'teacher':
        return "Unauthorized", 403

    data = request.form
    class_id = data.get('class_id')
    student_id = data.get('student_id')
    payment_date = data.get('payment_date')
    period = normalize_period(data.get('period'))
    
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            # Check for duplicate payment in this period
            cursor.execute("""
                SELECT p.id, p.amount, p.payment_date, u.name as student_name
                FROM payments p
                JOIN users u ON p.student_id = u.id
                WHERE p.class_id = %s AND p.student_id = %s AND p.period = %s
            """, (class_id, student_id, period))
            existing = cursor.fetchone()
            if existing:
                flash(f"Payment already recorded: {existing['student_name']} has already paid LKR {existing['amount']:,.2f} for period {period} on {existing['payment_date']}. Duplicate payment prevented.", "warning")
                return redirect(url_for('finance.manual_payment'))

            cursor.execute("SELECT fee FROM classes WHERE id = %s", (class_id,))
            class_row = cursor.fetchone()
            amount = class_row['fee'] if class_row else 0.0
            
            cursor.execute("""
                INSERT INTO payments (class_id, student_id, amount, payment_date, period) 
                VALUES (%s, %s, %s, %s, %s)
            """, (class_id, student_id, amount, payment_date, period))
            conn.commit()
            flash('Payment recorded successfully!', 'success')
        return redirect(url_for('finance.manual_payment'))
    except Exception as e:
        flash(f'Error recording payment: {str(e)}', 'error')
        return redirect(url_for('finance.manual_payment'))
    finally:
        conn.close()


@finance_bp.route('/payments/manual', methods=['GET', 'POST'])
def manual_payment():
    # Allow teacher, moderator, admin, superadmin to record payments
    if session.get('role') not in ('teacher', 'moderator', 'admin', 'superadmin'):
        return "Unauthorized", 403

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            if request.method == 'GET':
                if session.get('role') == 'teacher':
                    cursor.execute("SELECT u.id, u.name FROM users u WHERE u.id = %s", (session['user_id'],))
                    teachers = cursor.fetchall()
                    cursor.execute("""
                        SELECT id, subject, teacher_id, fee, %s as teacher_name 
                        FROM classes 
                        WHERE teacher_id = %s 
                        ORDER BY subject
                    """, (session.get('name', 'Teacher'), session['user_id']))
                    classes = cursor.fetchall()
                else:
                    cursor.execute("SELECT id, name FROM users WHERE role = 'teacher' ORDER BY name")
                    teachers = cursor.fetchall()
                    cursor.execute("""
                        SELECT c.id, c.subject, c.teacher_id, c.fee, u.name as teacher_name 
                        FROM classes c 
                        JOIN users u ON c.teacher_id = u.id 
                        ORDER BY u.name, c.subject
                    """)
                    classes = cursor.fetchall()

                cursor.execute("""
                    SELECT e.class_id, u.id as student_id, u.name, u.email 
                    FROM enrollments e 
                    JOIN users u ON e.student_id = u.id 
                    ORDER BY u.name
                """)
                enrollments = cursor.fetchall()

                today = datetime.date.today().isoformat()
                default_period = datetime.date.today().strftime('%Y-%m')
                selected_teacher_id = request.args.get('teacher_id')
                selected_class_id = request.args.get('class_id')

                return render_template('manual_payment.html', 
                                       teachers=teachers, 
                                       classes=classes, 
                                       enrollments=enrollments,
                                       today=today,
                                       default_period=default_period,
                                       selected_teacher_id=selected_teacher_id,
                                       selected_class_id=selected_class_id)

            data = request.form
            class_id = data.get('class_id')
            student_id = data.get('student_id')
            payment_date = data.get('payment_date')
            period = normalize_period(data.get('period'))
            teacher_id = data.get('teacher_id')

            # permissions: teacher must own class
            if session.get('role') == 'teacher':
                cursor.execute("SELECT 1 FROM classes WHERE id = %s AND teacher_id = %s", (class_id, session['user_id']))
                if not cursor.fetchone():
                    return "Invalid class or unauthorized", 400

            # Duplicate payment validation
            cursor.execute("""
                SELECT p.id, p.amount, p.payment_date, u.name as student_name
                FROM payments p
                JOIN users u ON p.student_id = u.id
                WHERE p.class_id = %s AND p.student_id = %s AND p.period = %s
            """, (class_id, student_id, period))
            existing = cursor.fetchone()
            if existing:
                flash(f"Payment already recorded: {existing['student_name']} has already paid LKR {existing['amount']:,.2f} for period {period} on {existing['payment_date']}. Duplicate payment prevented.", "warning")
                return redirect(url_for('finance.manual_payment', teacher_id=teacher_id or '', class_id=class_id or ''))

            cursor.execute("SELECT fee FROM classes WHERE id = %s", (class_id,))
            class_row = cursor.fetchone()
            amount = class_row['fee'] if class_row else 0.0

            cursor.execute("INSERT INTO payments (class_id, student_id, amount, payment_date, period) VALUES (%s,%s,%s,%s,%s)",
                           (class_id, student_id, amount, payment_date, period))
            conn.commit()
            flash('Payment recorded successfully!', 'success')
            # Redirect back to the form to easily record another payment, retaining course filter if any
            return redirect(url_for('finance.manual_payment', teacher_id=teacher_id or '', class_id=class_id or ''))
    except Exception as e:
        flash(f'Error recording payment: {str(e)}', 'error')
        return redirect(url_for('finance.manual_payment'))
    finally:
        conn.close()

@finance_bp.route('/expenses/add', methods=['POST'])
def add_expense():
    if session.get('role') != 'teacher':
        return "Unauthorized", 403
        
    data = request.form
    description = data.get('description')
    amount = data.get('amount')
    expense_date = data.get('expense_date')
    
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                INSERT INTO expenses (teacher_id, description, amount, expense_date) 
                VALUES (%s, %s, %s, %s)
            """, (session['user_id'], description, amount, expense_date))
            conn.commit()
        return redirect(url_for('analytics.teacher_dashboard'))
    finally:
        conn.close()

@finance_bp.route('/payments/student', methods=['GET'])
def student_payments():
    if session.get('role') != 'student':
        return "Unauthorized", 403
        
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                SELECT c.subject, p.amount, p.payment_date, p.period
                FROM payments p
                JOIN classes c ON p.class_id = c.id
                WHERE p.student_id = %s
                ORDER BY p.payment_date DESC
            """, (session['user_id'],))
            payments = cursor.fetchall()
            return render_template('payments_student.html', payments=payments)
    finally:
        conn.close()
@finance_bp.route('/income/report', methods=['GET'])
def income_report():
    if session.get('role') not in ('teacher', 'moderator', 'superadmin'):
        return "Unauthorized", 403
        
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    target_teacher_id = request.args.get('teacher_id')
    
    from datetime import date
    if not start_date:
        start_date = date.today().replace(day=1).isoformat()
    if not end_date:
        end_date = date.today().isoformat()
        
    teacher_id = None
    if session['role'] == 'teacher':
        teacher_id = session['user_id']
    elif target_teacher_id:
        teacher_id = target_teacher_id

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            # Dropdowns for admin/moderator
            teachers = []
            if session['role'] in ('moderator', 'superadmin'):
                cursor.execute("SELECT id, name FROM users WHERE role = 'teacher' ORDER BY name")
                teachers = cursor.fetchall()

            # Query Income (Tutoring Fees)
            if teacher_id:
                cursor.execute("""
                    SELECT p.*, c.subject, u.name as student_name, t.name as teacher_name
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    JOIN users u ON p.student_id = u.id
                    JOIN users t ON c.teacher_id = t.id
                    WHERE c.teacher_id = %s AND p.payment_date BETWEEN %s AND %s
                    ORDER BY p.payment_date DESC
                """, (teacher_id, start_date, end_date))
            else:
                cursor.execute("""
                    SELECT p.*, c.subject, u.name as student_name, t.name as teacher_name
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    JOIN users u ON p.student_id = u.id
                    JOIN users t ON c.teacher_id = t.id
                    WHERE p.payment_date BETWEEN %s AND %s
                    ORDER BY p.payment_date DESC
                """, (start_date, end_date))
            payments = cursor.fetchall()
            
            total_income = sum(float(p['amount']) for p in payments)
            
            # Group by class for summary
            if teacher_id:
                cursor.execute("""
                    SELECT CONCAT(c.subject, ' - ', t.name) as subject, SUM(p.amount) as total
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    JOIN users t ON t.id = c.teacher_id
                    WHERE c.teacher_id = %s AND p.payment_date BETWEEN %s AND %s
                    GROUP BY c.id, c.subject, t.name
                """, (teacher_id, start_date, end_date))
            else:
                cursor.execute("""
                    SELECT CONCAT(c.subject, ' - ', t.name) as subject, SUM(p.amount) as total
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    JOIN users t ON t.id = c.teacher_id
                    WHERE p.payment_date BETWEEN %s AND %s
                    GROUP BY c.id, c.subject, t.name
                """, (start_date, end_date))
            class_summaries = cursor.fetchall()

            # Group by month for monthly-wise report
            if teacher_id:
                cursor.execute("""
                    SELECT DATE_FORMAT(p.payment_date, '%%Y-%%m') as month, SUM(p.amount) as total
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    WHERE c.teacher_id = %s AND p.payment_date BETWEEN %s AND %s
                    GROUP BY month
                    ORDER BY month DESC
                """, (teacher_id, start_date, end_date))
            else:
                cursor.execute("""
                    SELECT DATE_FORMAT(p.payment_date, '%%Y-%%m') as month, SUM(p.amount) as total
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    WHERE p.payment_date BETWEEN %s AND %s
                    GROUP BY month
                    ORDER BY month DESC
                """, (start_date, end_date))
            monthly_summaries = cursor.fetchall()

            return render_template('income_report.html', 
                                   payments=payments, 
                                   total_income=total_income,
                                   class_summaries=class_summaries,
                                   monthly_summaries=monthly_summaries,
                                   start_date=start_date,
                                   end_date=end_date,
                                   teachers=teachers,
                                   selected_teacher=int(teacher_id) if teacher_id else None)
    finally:
        conn.close()

@finance_bp.route('/income/report/export', methods=['GET'])
def export_income_report():
    if session.get('role') not in ('teacher', 'moderator', 'superadmin'):
        return "Unauthorized", 403

    export_format = request.args.get('format', 'csv').lower()
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    target_teacher_id = request.args.get('teacher_id')
    
    from datetime import date
    if not start_date:
        start_date = date.today().replace(day=1).isoformat()
    if not end_date:
        end_date = date.today().isoformat()
        
    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            teacher_name = "All Teachers"
            if session['role'] == 'teacher':
                teacher_id = session['user_id']
                cursor.execute("SELECT name FROM users WHERE id = %s", (teacher_id,))
                t_row = cursor.fetchone()
                teacher_name = t_row['name'] if t_row else "Teacher"
                cursor.execute("""
                    SELECT p.id, p.payment_date, u.name as student_name, c.subject, t.name as teacher_name, p.period, p.amount
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    JOIN users u ON p.student_id = u.id
                    JOIN users t ON c.teacher_id = t.id
                    WHERE c.teacher_id = %s AND p.payment_date BETWEEN %s AND %s
                    ORDER BY p.payment_date DESC
                """, (teacher_id, start_date, end_date))
            elif target_teacher_id:
                cursor.execute("SELECT name FROM users WHERE id = %s", (target_teacher_id,))
                t_row = cursor.fetchone()
                teacher_name = t_row['name'] if t_row else f"Teacher #{target_teacher_id}"
                cursor.execute("""
                    SELECT p.id, p.payment_date, u.name as student_name, c.subject, t.name as teacher_name, p.period, p.amount
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    JOIN users u ON p.student_id = u.id
                    JOIN users t ON c.teacher_id = t.id
                    WHERE c.teacher_id = %s AND p.payment_date BETWEEN %s AND %s
                    ORDER BY p.payment_date DESC
                """, (target_teacher_id, start_date, end_date))
            else:
                cursor.execute("""
                    SELECT p.id, p.payment_date, u.name as student_name, c.subject, t.name as teacher_name, p.period, p.amount
                    FROM payments p
                    JOIN classes c ON p.class_id = c.id
                    JOIN users u ON p.student_id = u.id
                    JOIN users t ON c.teacher_id = t.id
                    WHERE p.payment_date BETWEEN %s AND %s
                    ORDER BY p.payment_date DESC
                """, (start_date, end_date))

            payments = cursor.fetchall()
            total_income = sum(float(p['amount']) for p in payments)
            filename_base = f"financial_audit_report_{start_date}_to_{end_date}"

            if export_format == 'csv':
                import io, csv
                output = io.StringIO()
                output.write('\ufeff') # UTF-8 BOM
                writer = csv.writer(output)
                writer.writerow(["NS Learnytics — Financial Audit Report"])
                writer.writerow(["Reporting Period", f"{start_date} to {end_date}"])
                writer.writerow(["Teacher Filter", teacher_name])
                writer.writerow(["Total Revenue (LKR)", f"{total_income:,.2f}"])
                writer.writerow(["Total Transactions", len(payments)])
                writer.writerow([])
                writer.writerow(["Payment ID", "Date", "Student Name", "Course / Subject", "Teacher", "Billing Period", "Amount (LKR)"])
                for p in payments:
                    writer.writerow([
                        p['id'],
                        str(p['payment_date']),
                        p['student_name'],
                        p['subject'],
                        p['teacher_name'],
                        p['period'],
                        f"{float(p['amount']):.2f}"
                    ])
                
                output.seek(0)
                from flask import Response
                return Response(
                    output.getvalue(),
                    mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment;filename={filename_base}.csv"}
                )

            elif export_format in ('excel', 'xlsx'):
                import io, openpyxl
                from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
                from flask import send_file

                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "Financial Audit"

                header_font = Font(name="Calibri", size=14, bold=True, color="1E293B")
                sub_font = Font(name="Calibri", size=10, italic=True, color="64748B")
                tbl_header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
                tbl_header_fill = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
                total_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
                bold_font = Font(name="Calibri", size=11, bold=True)
                thin_border = Border(
                    left=Side(style='thin', color='CBD5E1'),
                    right=Side(style='thin', color='CBD5E1'),
                    top=Side(style='thin', color='CBD5E1'),
                    bottom=Side(style='thin', color='CBD5E1')
                )

                # Report Banner
                ws.append(["NS Learnytics — Financial Audit Report"])
                ws.cell(row=1, column=1).font = header_font
                ws.append([f"Period: {start_date} to {end_date} | Teacher: {teacher_name}"])
                ws.cell(row=2, column=1).font = sub_font
                ws.append([f"Generated: {date.today().isoformat()} | Total Revenue: LKR {total_income:,.2f}"])
                ws.cell(row=3, column=1).font = sub_font
                ws.append([]) # Blank

                # Table Header
                headers = ["ID", "Payment Date", "Student Name", "Course / Subject", "Teacher", "Billing Period", "Amount (LKR)"]
                ws.append(headers)
                header_row = 5
                for col_idx in range(1, len(headers) + 1):
                    cell = ws.cell(row=header_row, column=col_idx)
                    cell.font = tbl_header_font
                    cell.fill = tbl_header_fill
                    cell.alignment = Alignment(horizontal="center" if col_idx in (1, 2, 6) else ("right" if col_idx == 7 else "left"))
                    cell.border = thin_border

                # Data rows
                for row_idx, p in enumerate(payments, start=header_row + 1):
                    ws.append([
                        p['id'],
                        str(p['payment_date']),
                        p['student_name'],
                        p['subject'],
                        p['teacher_name'],
                        p['period'],
                        float(p['amount'])
                    ])
                    ws.cell(row=row_idx, column=1).alignment = Alignment(horizontal="center")
                    ws.cell(row=row_idx, column=2).alignment = Alignment(horizontal="center")
                    ws.cell(row=row_idx, column=6).alignment = Alignment(horizontal="center")
                    amt_cell = ws.cell(row=row_idx, column=7)
                    amt_cell.number_format = '#,##0.00'
                    amt_cell.alignment = Alignment(horizontal="right")
                    for c_idx in range(1, len(headers) + 1):
                        ws.cell(row=row_idx, column=c_idx).border = thin_border

                # Summary Row
                total_row = header_row + len(payments) + 1
                ws.append(["", "", "", "", "", "TOTAL REVENUE:", total_income])
                for c_idx in range(1, len(headers) + 1):
                    cell = ws.cell(row=total_row, column=c_idx)
                    cell.font = bold_font
                    cell.fill = total_fill
                    cell.border = thin_border
                total_cell = ws.cell(row=total_row, column=7)
                total_cell.number_format = '#,##0.00'
                total_cell.alignment = Alignment(horizontal="right")

                # Column widths
                for col in ws.columns:
                    max_len = max(len(str(cell.value or '')) for cell in col)
                    col_letter = openpyxl.utils.get_column_letter(col[0].column)
                    ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

                buf = io.BytesIO()
                wb.save(buf)
                buf.seek(0)
                return send_file(
                    buf,
                    mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    as_attachment=True,
                    download_name=f"{filename_base}.xlsx"
                )

            elif export_format == 'pdf':
                import io
                from reportlab.lib.pagesizes import letter, landscape
                from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
                from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
                from reportlab.lib import colors
                from flask import send_file

                buf = io.BytesIO()
                doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=30, rightMargin=30, topMargin=30, bottomMargin=30)
                styles = getSampleStyleSheet()

                title_style = ParagraphStyle(
                    'TitleStyle',
                    parent=styles['Heading1'],
                    fontSize=16,
                    leading=20,
                    textColor=colors.HexColor('#0f766e')
                )
                meta_style = ParagraphStyle(
                    'MetaStyle',
                    parent=styles['Normal'],
                    fontSize=8.5,
                    leading=12,
                    textColor=colors.HexColor('#64748b')
                )

                elements = [
                    Paragraph("NS Learnytics — Financial Audit & Revenue Report", title_style),
                    Spacer(1, 4),
                    Paragraph(f"Reporting Period: <b>{start_date}</b> to <b>{end_date}</b> &nbsp;|&nbsp; Instructor Filter: <b>{teacher_name}</b> &nbsp;|&nbsp; Generated on: {date.today().isoformat()}", meta_style),
                    Paragraph(f"Total Collections: <b>{len(payments)} Payments</b> &nbsp;|&nbsp; Cumulative Revenue: <b>LKR {total_income:,.2f}</b>", meta_style),
                    Spacer(1, 12)
                ]

                # Table Data
                tbl_data = [["ID", "Payment Date", "Student Name", "Course / Subject", "Teacher", "Period", "Amount (LKR)"]]
                for p in payments:
                    tbl_data.append([
                        str(p['id']),
                        str(p['payment_date']),
                        p['student_name'],
                        p['subject'],
                        p['teacher_name'],
                        str(p['period']),
                        f"{float(p['amount']):,.2f}"
                    ])
                
                tbl_data.append(["", "", "", "", "", "TOTAL:", f"{total_income:,.2f}"])

                t = Table(tbl_data, colWidths=[35, 75, 150, 120, 130, 85, 100])
                t.setStyle(TableStyle([
                    ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f766e')),
                    ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                    ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                    ('FONTSIZE', (0, 0), (-1, 0), 9),
                    ('ALIGN', (0, 0), (-1, 0), 'LEFT'),
                    ('ALIGN', (0, 0), (0, -1), 'CENTER'),
                    ('ALIGN', (1, 0), (1, -1), 'CENTER'),
                    ('ALIGN', (5, 0), (5, -1), 'CENTER'),
                    ('ALIGN', (6, 0), (6, -1), 'RIGHT'),
                    ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
                    ('FONTSIZE', (0, 1), (-1, -1), 8.5),
                    ('ROWBACKGROUNDS', (0, 1), (-1, -2), [colors.HexColor('#ffffff'), colors.HexColor('#f8fafc')]),
                    ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#cbd5e1')),
                    ('FONTNAME', (0, -1), (-1, -1), 'Helvetica-Bold'),
                    ('BACKGROUND', (0, -1), (-1, -1), colors.HexColor('#f1f5f9')),
                    ('TEXTCOLOR', (0, -1), (-1, -1), colors.HexColor('#0f766e')),
                ]))
                elements.append(t)
                doc.build(elements)
                buf.seek(0)

                return send_file(
                    buf,
                    mimetype="application/pdf",
                    as_attachment=True,
                    download_name=f"{filename_base}.pdf"
                )
            else:
                return "Invalid export format", 400
    finally:
        conn.close()


@finance_bp.route('/payments/import', methods=['GET'])
def import_payments_view():
    role = session.get('role')
    if role not in ('teacher', 'moderator', 'admin', 'superadmin'):
        return "Unauthorized", 403

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            if role == 'teacher':
                cursor.execute("""
                    SELECT c.id, c.subject, c.schedule, c.fee, COUNT(e.student_id) as student_count
                    FROM classes c
                    LEFT JOIN enrollments e ON c.id = e.class_id
                    WHERE c.teacher_id = %s
                    GROUP BY c.id, c.subject, c.schedule, c.fee
                    ORDER BY c.subject
                """, (session['user_id'],))
                classes = cursor.fetchall()
                teachers = []
            else:
                cursor.execute("SELECT id, name FROM users WHERE role = 'teacher' ORDER BY name")
                teachers = cursor.fetchall()
                cursor.execute("""
                    SELECT c.id, c.subject, c.schedule, c.teacher_id, c.fee, u.name as teacher_name, COUNT(e.student_id) as student_count
                    FROM classes c
                    JOIN users u ON c.teacher_id = u.id
                    LEFT JOIN enrollments e ON c.id = e.class_id
                    GROUP BY c.id, c.subject, c.schedule, c.teacher_id, c.fee, u.name
                    ORDER BY c.subject
                """)
                classes = cursor.fetchall()

            today_date = datetime.date.today().isoformat()
            current_period = datetime.date.today().strftime('%Y-%m')
            selected_class_id = request.args.get('class_id', type=int)

            return render_template('payment_import.html',
                                   classes=classes,
                                   teachers=teachers,
                                   today_date=today_date,
                                   current_period=current_period,
                                   selected_class_id=selected_class_id)
    finally:
        conn.close()


@finance_bp.route('/payments/template/<int:class_id>', methods=['GET'])
def download_payment_template(class_id):
    role = session.get('role')
    if role not in ('teacher', 'moderator', 'admin', 'superadmin'):
        return "Unauthorized", 403

    export_format = request.args.get('format', 'xlsx').lower()
    period = normalize_period(request.args.get('period'))
    payment_date = request.args.get('payment_date') or datetime.date.today().isoformat()

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            if role == 'teacher':
                cursor.execute("SELECT id, subject, fee FROM classes WHERE id = %s AND teacher_id = %s", (class_id, session['user_id']))
            else:
                cursor.execute("SELECT id, subject, fee FROM classes WHERE id = %s", (class_id,))
            class_row = cursor.fetchone()
            if not class_row:
                return "Class not found or unauthorized", 404

            class_fee = float(class_row['fee'] or 0.0)
            subject_slug = "".join(c for c in class_row['subject'] if c.isalnum() or c in (' ', '_', '-')).strip().replace(' ', '_')

            # Fetch enrolled students
            cursor.execute("""
                SELECT u.id, u.name, u.email
                FROM enrollments e
                JOIN users u ON e.student_id = u.id
                WHERE e.class_id = %s
                ORDER BY u.name
            """, (class_id,))
            students = cursor.fetchall()

            if export_format == 'csv':
                import csv
                import io
                output = io.StringIO()
                output.write('\ufeff')  # UTF-8 BOM
                writer = csv.writer(output)
                writer.writerow(['student_id', 'student_name', 'email', 'monthly_fee', 'billing_month', 'payment_date', 'status', 'remarks'])
                for s in students:
                    writer.writerow([s['id'], s['name'], s['email'] or '', f"{class_fee:.2f}", period, payment_date, 'Unpaid', ''])

                resp = Response(output.getvalue(), mimetype='text/csv')
                resp.headers['Content-Disposition'] = f'attachment; filename=fee_template_{subject_slug}_{period}.csv'
                return resp

            # Default: Excel .xlsx
            import io
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
            from openpyxl.worksheet.datavalidation import DataValidation

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Class Fee Roster"

            header_fill = PatternFill(start_color="0F766E", end_color="0F766E", fill_type="solid")
            header_font = Font(name="Arial", size=11, bold=True, color="FFFFFF")
            thin_border = Border(
                left=Side(style='thin', color='E2E8F0'),
                right=Side(style='thin', color='E2E8F0'),
                top=Side(style='thin', color='E2E8F0'),
                bottom=Side(style='thin', color='E2E8F0')
            )

            headers = ['Student ID', 'Student Name', 'Email', 'Monthly Fee (LKR)', 'Billing Month (YYYY-MM)', 'Payment Date', 'Status (Paid/Unpaid)', 'Remarks']
            ws.append(headers)

            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=col_idx)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

            for s in students:
                ws.append([s['id'], s['name'], s['email'] or '', class_fee, period, payment_date, 'Unpaid', ''])

            # Apply cell styling
            for row in ws.iter_rows(min_row=2, max_row=len(students) + 1, min_col=1, max_col=len(headers)):
                for cell in row:
                    cell.border = thin_border
                    cell.font = Font(name="Arial", size=10)
                    if cell.column == 1:
                        cell.alignment = Alignment(horizontal="center")
                    elif cell.column == 4:
                        cell.alignment = Alignment(horizontal="right")
                        cell.number_format = '#,##0.00'
                    elif cell.column in (5, 6, 7):
                        cell.alignment = Alignment(horizontal="center")

            # Add dropdown validation for Status column (default Unpaid, change to Paid for paying students)
            dv = DataValidation(type='list', formula1='"Paid,Unpaid"', allow_blank=True)
            ws.add_data_validation(dv)
            max_row = max(len(students) + 10, 50)
            dv.add(f'G2:G{max_row}')

            # Auto-fit column widths
            for col in ws.columns:
                max_len = max(len(str(cell.value or '')) for cell in col)
                col_letter = openpyxl.utils.get_column_letter(col[0].column)
                ws.column_dimensions[col_letter].width = max(max_len + 5, 14)

            ws.row_dimensions[1].height = 28

            buf = io.BytesIO()
            wb.save(buf)
            buf.seek(0)

            resp = Response(buf.getvalue(), mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
            resp.headers['Content-Disposition'] = f'attachment; filename=fee_template_{subject_slug}_{period}.xlsx'
            return resp
    finally:
        conn.close()


@finance_bp.route('/payments/import', methods=['POST'])
def import_payments_post():
    role = session.get('role')
    if role not in ('teacher', 'moderator', 'admin', 'superadmin'):
        return "Unauthorized", 403

    class_id = request.form.get('class_id', type=int)
    default_period = normalize_period(request.form.get('default_period'))
    default_payment_date = (request.form.get('default_payment_date') or '').strip()
    send_notifications = bool(request.form.get('send_notifications'))
    file = request.files.get('file')

    if not class_id:
        flash('Please select a valid class section.', 'error')
        return redirect(url_for('finance.import_payments_view'))

    if not default_payment_date:
        default_payment_date = datetime.date.today().isoformat()

    if not file or not file.filename:
        flash('Please select an Excel (.xlsx) or CSV (.csv) file to import.', 'error')
        return redirect(url_for('finance.import_payments_view', class_id=class_id))

    filename = file.filename.lower()
    if not (filename.endswith('.csv') or filename.endswith('.xlsx') or filename.endswith('.xls')):
        flash('Unsupported file format. Please upload a .xlsx or .csv fee spreadsheet.', 'error')
        return redirect(url_for('finance.import_payments_view', class_id=class_id))

    conn = get_db_connection()
    try:
        with conn.cursor() as cursor:
            # Check teacher permission
            if role == 'teacher':
                cursor.execute("SELECT id, subject, fee FROM classes WHERE id = %s AND teacher_id = %s", (class_id, session['user_id']))
            else:
                cursor.execute("SELECT id, subject, fee FROM classes WHERE id = %s", (class_id,))
            class_row = cursor.fetchone()
            if not class_row:
                flash('Unauthorized or invalid class section.', 'error')
                return redirect(url_for('finance.import_payments_view'))

            class_subject = class_row['subject']
            standard_fee = float(class_row['fee'] or 0.0)

            # Enrolled students for validation
            cursor.execute("SELECT student_id FROM enrollments WHERE class_id = %s", (class_id,))
            enrolled_student_ids = {row['student_id'] for row in cursor.fetchall()}

            # Parse file rows into raw_rows
            if filename.endswith('.csv'):
                import csv
                import io
                try:
                    file_bytes = file.read()
                    for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
                        try:
                            text = file_bytes.decode(enc)
                            break
                        except UnicodeDecodeError:
                            continue
                    else:
                        text = file_bytes.decode('utf-8', errors='ignore')

                    stream = io.StringIO(text, newline=None)
                    reader = csv.reader(stream)
                    raw_rows = list(reader)
                except Exception as e:
                    flash(f'Failed to parse CSV file: {str(e)}', 'error')
                    return redirect(url_for('finance.import_payments_view', class_id=class_id))

            else:
                import io
                import openpyxl
                try:
                    wb = openpyxl.load_workbook(io.BytesIO(file.read()), data_only=True)
                    ws = wb.active
                    raw_rows = list(ws.iter_rows(values_only=True))
                except Exception as e:
                    flash(f'Failed to parse Excel workbook: {str(e)}', 'error')
                    return redirect(url_for('finance.import_payments_view', class_id=class_id))

            if not raw_rows:
                flash('The uploaded file is empty.', 'error')
                return redirect(url_for('finance.import_payments_view', class_id=class_id))

            # Find header indices
            header_row = [str(col or '').strip().lower() for col in raw_rows[0]]
            id_idx = None
            status_idx = None
            amount_idx = None
            period_idx = None
            date_idx = None

            for idx, h in enumerate(header_row):
                clean_h = h.replace('_', ' ').replace('-', ' ').strip()
                if clean_h in ('student id', 'studentid', 'id', 'student no', 'reg no'):
                    id_idx = idx
                elif clean_h in ('status', 'status (paid/unpaid)', 'payment status', 'fee status', 'paid'):
                    status_idx = idx
                elif clean_h in ('monthly fee (lkr)', 'monthly fee', 'amount', 'fee', 'payment amount', 'amount (lkr)'):
                    amount_idx = idx
                elif clean_h in ('billing month (yyyy mm)', 'billing month', 'period', 'month', 'billing period'):
                    period_idx = idx
                elif clean_h in ('payment date', 'date', 'paid date', 'transaction date'):
                    date_idx = idx

            # Fallbacks
            if id_idx is None:
                id_idx = 0
            if status_idx is None:
                if len(header_row) >= 7:
                    status_idx = 6
                elif len(header_row) >= 4:
                    status_idx = 3
                else:
                    status_idx = 1

            paid_count = 0
            unpaid_count = 0
            duplicates_skipped = 0
            unregistered_skipped = 0
            total_collected = 0.0

            for row_num, row in enumerate(raw_rows[1:], start=2):
                if not row or all(c is None or str(c).strip() == '' for c in row):
                    continue

                try:
                    raw_id = row[id_idx] if len(row) > id_idx else None
                    if raw_id is None or str(raw_id).strip() == '':
                        continue

                    # Extract integer student ID
                    student_id = int(float(str(raw_id).strip()))

                    # Verify enrollment in this class
                    if student_id not in enrolled_student_ids:
                        unregistered_skipped += 1
                        continue

                    # Extract status
                    raw_status = str(row[status_idx] or '').strip().lower() if len(row) > status_idx else 'unpaid'
                    if raw_status in ('paid', 'p', '1', 'true', 'yes', 'y'):
                        is_paid = True
                    else:
                        is_paid = False

                    if not is_paid:
                        unpaid_count += 1
                        continue

                    # Extract amount
                    amount = standard_fee
                    if amount_idx is not None and len(row) > amount_idx and row[amount_idx] is not None:
                        try:
                            clean_amt_str = str(row[amount_idx]).replace(',', '').strip()
                            parsed_amt = float(clean_amt_str)
                            if parsed_amt > 0:
                                amount = parsed_amt
                        except (ValueError, TypeError):
                            pass

                    # Extract period
                    row_period = default_period
                    if period_idx is not None and len(row) > period_idx and row[period_idx]:
                        val_p = str(row[period_idx]).strip()
                        if val_p:
                            row_period = normalize_period(val_p)

                    # Extract payment date
                    row_date = default_payment_date
                    if date_idx is not None and len(row) > date_idx and row[date_idx]:
                        val_d = row[date_idx]
                        if isinstance(val_d, (datetime.date, datetime.datetime)):
                            row_date = val_d.strftime('%Y-%m-%d')
                        elif isinstance(val_d, str) and val_d.strip():
                            val_d_str = val_d.strip()
                            for fmt in ('%Y-%m-%d', '%Y/%m/%d', '%d-%m-%Y', '%d/%m/%Y'):
                                try:
                                    row_date = datetime.datetime.strptime(val_d_str, fmt).strftime('%Y-%m-%d')
                                    break
                                except ValueError:
                                    pass

                    # Check duplicate payment
                    cursor.execute("""
                        SELECT id, amount, payment_date FROM payments
                        WHERE class_id = %s AND student_id = %s AND period = %s
                    """, (class_id, student_id, row_period))
                    existing = cursor.fetchone()

                    if existing:
                        duplicates_skipped += 1
                        continue

                    # Insert payment
                    cursor.execute("""
                        INSERT INTO payments (class_id, student_id, amount, payment_date, period)
                        VALUES (%s, %s, %s, %s, %s)
                    """, (class_id, student_id, amount, row_date, row_period))
                    paid_count += 1
                    total_collected += amount

                    # Notifications
                    if send_notifications:
                        # Fetch student name
                        cursor.execute("SELECT name FROM users WHERE id = %s", (student_id,))
                        s_name_row = cursor.fetchone()
                        s_name = s_name_row['name'] if s_name_row else 'Student'

                        # Student notification
                        student_msg = f"Tuition Fee Receipt: LKR {amount:,.2f} recorded for {class_subject} ({row_period}) on {row_date}."
                        cursor.execute("""
                            INSERT INTO notifications (user_id, message, type)
                            VALUES (%s, %s, 'fee_payment')
                        """, (student_id, student_msg))

                        # Parents notifications
                        cursor.execute("""
                            SELECT parent_id FROM parent_student_links
                            WHERE student_id = %s AND status = 'approved'
                        """, (student_id,))
                        parent_links = cursor.fetchall()
                        for pl in parent_links:
                            parent_msg = f"Tuition Fee Receipt: LKR {amount:,.2f} recorded for {s_name} in {class_subject} ({row_period}) on {row_date}."
                            cursor.execute("""
                                INSERT INTO notifications (user_id, message, type)
                                VALUES (%s, %s, 'fee_payment')
                            """, (pl['parent_id'], parent_msg))

                except Exception:
                    continue

            conn.commit()

            # Construct flash feedback message
            msg_parts = [f"Successfully recorded {paid_count} fee payment(s) totaling LKR {total_collected:,.2f} for {class_subject} ({default_period})."]
            if duplicates_skipped > 0:
                msg_parts.append(f"{duplicates_skipped} duplicate payment(s) safely prevented.")
            if unpaid_count > 0:
                msg_parts.append(f"{unpaid_count} student(s) remained marked Unpaid.")
            if unregistered_skipped > 0:
                msg_parts.append(f"{unregistered_skipped} unlisted ID(s) skipped.")

            flash(" ".join(msg_parts), "success" if paid_count > 0 else "info")
            return redirect(url_for('finance.import_payments_view', class_id=class_id))
    except Exception as e:
        flash(f'An unexpected error occurred during fee spreadsheet import: {str(e)}', 'error')
        return redirect(url_for('finance.import_payments_view', class_id=class_id))
    finally:
        conn.close()
