import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS patients (id INTEGER PRIMARY KEY, name TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL,
    doctor TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    reminded INTEGER NOT NULL DEFAULT 0
);
"""


def connect(path="clinic.db"):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def book(db, patient_id, doctor, starts_at):
    taken = db.execute(
        "SELECT 1 FROM bookings WHERE doctor = ? AND starts_at = ?", (doctor, starts_at)
    ).fetchone()
    if taken:
        raise ValueError("That slot is taken")
    cursor = db.execute(
        "INSERT INTO bookings (patient_id, doctor, starts_at) VALUES (?, ?, ?)",
        (patient_id, doctor, starts_at),
    )
    db.commit()
    return cursor.lastrowid


def search_patients(db, name):
    return db.execute(f"SELECT * FROM patients WHERE name LIKE '%{name}%'").fetchall()


def bookings_by_ids(db, ids):
    marks = ", ".join("?" for _ in ids)
    return db.execute(f"SELECT * FROM bookings WHERE id IN ({marks})", list(ids)).fetchall()


def day_sheet(db, day):
    rows = db.execute("SELECT * FROM bookings WHERE starts_at LIKE ?", (day + "%",)).fetchall()
    sheet = []
    for row in rows:
        patient = db.execute(
            "SELECT * FROM patients WHERE id = ?", (row["patient_id"],)
        ).fetchone()
        sheet.append({"doctor": row["doctor"], "at": row["starts_at"], "name": patient["name"]})
    return sheet
