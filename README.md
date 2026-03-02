# 🚌 BusTrail — Bus Timetable Web Application

A full-featured Flask web app for searching bus schedules, with an admin dashboard for route management.

---

## Quick Start

### 1. Install dependencies
```bash
pip install -r requirements.txt
```

### 2. Run the app
```bash
python app.py
```

Visit: http://localhost:5000

---

## Admin Panel

URL: http://localhost:5000/admin/login

Default credentials:
- **Username:** `admin`
- **Password:** `admin123`

> ⚠️ Change these immediately after first login (edit `init_db()` in `app.py`)

---

## Loading Data

### Option A: CSV Upload
Go to **Admin → Upload CSV** and upload a file with these columns:

```
from_location,to_location,bus_name,departure_time
Kolkata,Purulia,Rocket Express,06:30
Howrah,Bankura,Express Deluxe,07:45
```

### Option B: Add routes manually
Go to **Admin → Add Route** and fill in the form.

---

## Project Structure

```
bustimetable/
├── app.py                  # Main Flask application
├── requirements.txt
└── templates/
    ├── base.html           # Shared nav + layout
    ├── index.html          # Home page + search
    ├── search_results.html # Search results
    ├── all_routes.html     # Route browser
    ├── route_detail.html   # Full timetable + time filters
    └── admin/
        ├── base_admin.html # Admin layout + sidebar
        ├── login.html      # Login page
        ├── dashboard.html  # Stats + quick actions
        ├── routes.html     # Route list with pagination
        ├── add_route.html  # Add route form
        ├── edit_route.html # Edit/delete form
        └── upload_csv.html # Bulk CSV upload
```

---

## Production Deployment

Set environment variables:
```bash
export SECRET_KEY="your-very-secret-key"
export DATABASE_URL="mysql://user:pass@host/dbname"
```

Use Gunicorn:
```bash
gunicorn -w 4 app:app
```

---

## Features

**User-facing:**
- 🔍 Search by departure + destination
- 💡 Smart auto-suggest (handles partial input & aliases like "cal" → Kolkata)
- 📋 All routes browser with filtering
- 🕐 Time-of-day filters (morning / afternoon / evening / night)
- 📱 Mobile responsive

**Admin:**
- 🔐 Secure login with session timeout
- 📊 Dashboard with key metrics
- ✏️ Full CRUD for routes
- 📁 CSV bulk import with validation + error reporting
- 🔍 Searchable, paginated route list
