import os

from flask import Flask, abort, g, jsonify, request, session

from . import store

app = Flask(__name__)
app.secret_key = os.environ["CLINIC_SECRET_KEY"]


@app.before_request
def open_database():
    g.db = store.connect()


@app.teardown_request
def close_database(_error):
    g.db.close()


def signed_in_patient():
    if "patient_id" not in session:
        abort(401)
    return session["patient_id"]


@app.post("/bookings")
def create_booking():
    patient_id = signed_in_patient()
    body = request.get_json()
    try:
        booking_id = store.book(g.db, patient_id, body["doctor"], body["starts_at"])
    except ValueError as error:
        return jsonify(error=str(error)), 409
    return jsonify(id=booking_id), 201


@app.delete("/bookings/<int:booking_id>")
def cancel_booking(booking_id):
    signed_in_patient()
    g.db.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))
    g.db.commit()
    return "", 204


@app.get("/patients")
def find_patients():
    if not session.get("is_staff"):
        abort(403)
    rows = store.search_patients(g.db, request.args.get("name", ""))
    return jsonify([dict(row) for row in rows])


if __name__ == "__main__":
    app.run()
