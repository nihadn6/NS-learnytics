# Synthetic institute demo

This snapshot contains the fictional Sri Lankan institute data used to demonstrate NS Learnytics. Teacher names were supplied for the demo; the student and parent records and activity are synthetic. It includes 500 students, 500 parents, 24 teachers, 2 administrators, 2 front-desk moderators, 24 classes, and the activity recorded from 1 August through 27 November 2026.

The manifest lists the exact table counts and file checksums. The snapshot includes attendance, monthly assessments, fee receipts, expenses, announcements, conversations, enrollment requests, parent links, notifications, assignments, submissions, and settings. The learning-file archive contains the corresponding downloadable materials and submissions. The student directory preserves the additional fictional profile details that the current app does not store in its database.

## Restore on another computer

1. Install the app's Python requirements and start MySQL with InnoDB enabled. The restore uses the same UTF-8 character set as the app.
2. Set `DB_HOST`, `DB_PORT`, `DB_USER`, and `DB_PASS` to your MySQL connection details. These settings are environment variables; this app does not automatically load a `.env` file.
3. From the repository folder, run:

   ```powershell
   python database/restore_demo.py --database ns_learnytics_demo
   ```

4. Set the database name and start the app:

   ```powershell
   $env:DB_NAME="ns_learnytics_demo"
   $env:OPENBLAS_NUM_THREADS="1"
   $env:OMP_NUM_THREADS="1"
   python app.py
   ```

5. Open `http://127.0.0.1:5000/login`. Use the fresh login details saved to `scratch/ns_learnytics_demo_logins.csv` on your computer. Keep that CSV local; `scratch/` is ignored by Git.

The target database must be new. The restore command refuses to overwrite an existing database or credentials file. It restores the table definitions and relationships, checks all row counts and references, and copies the learning files into `static/uploads/lms/`.

Current password hashes and QR authentication tokens are excluded from the snapshot. Restore generates unique new passwords and QR tokens. It does not reproduce passwords from another computer. This does not change credentials in the source database.

These records are demonstration fixtures, not evidence of real student performance or validated prediction accuracy.
