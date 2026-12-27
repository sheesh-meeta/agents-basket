# Clinic bookings

A small web service for a clinic with two doctors. Patients book a slot online, and the clinic
texts them a reminder the day before so that fewer people miss their appointments.

Missed appointments are the clinic's biggest cost, and the reminder is the reason this exists.

## Run

    pip install -r requirements.txt
    python -m clinic.app

Reminders are sent by `python -m clinic.reminders`, which runs every morning at 08:00.
