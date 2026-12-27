from datetime import datetime, timedelta

from . import store


def due(db, now):
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    return db.execute(
        "SELECT bookings.id, starts_at, phone FROM bookings"
        " JOIN patients ON patients.id = patient_id"
        " WHERE reminded = 0 AND starts_at LIKE ?",
        (tomorrow + "%",),
    ).fetchall()


def send(phone, text):
    print(f"SMS to {phone}: {text}")


def main():
    db = store.connect()
    for row in due(db, datetime.now()):
        send(row["phone"], f"Reminder: your appointment is at {row['starts_at']}")
        db.execute("UPDATE bookings SET reminded = 1 WHERE id = ?", (row["id"],))
        db.commit()


if __name__ == "__main__":
    main()
