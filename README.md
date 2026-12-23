# Hotel Automation System

An automated hotel operations management system built using Python and REST API integration. The application helps manage room allocation, guest arrivals, housekeeping, maintenance requests, and guest communication.

## Project Overview

The Hotel Automation System is designed to reduce manual work in hotel operations by automating routine tasks and responding to real-time hotel events.

## Key Features

- **Automated Room Allocation:** Checks room availability, room type, cleanliness, and guest requirements before assigning rooms.
- **Booking Management:** Tracks guest bookings and arrival events.
- **Housekeeping Automation:** Identifies checked-out rooms and schedules cleaning tasks.
- **Maintenance Management:** Handles repair requests and tracks room maintenance.
- **Guest Communication:** Processes guest messages and sends appropriate responses.
- **Event Monitoring:** Continuously monitors hotel events through API polling.
- **Logging and Error Handling:** Maintains execution logs and handles API or processing errors.

## Technology Stack

- **Programming Language:** Python
- **API Integration:** REST APIs
- **HTTP Requests:** Python Requests Library
- **Data Handling:** JSON
- **Logging:** Python Logging Module

## How It Works

1. Connects to the hotel management API using authentication.
2. Retrieves hotel rooms, bookings, and events.
3. Monitors new guest arrivals and assigns suitable rooms.
4. Tracks checkout events and schedules housekeeping.
5. Processes guest messages and maintenance requests.
6. Sends updates and actions through the hotel API.

## Setup and Execution

### 1. Clone the Repository

```bash
git clone https://github.com/AtawadkarAnjali/Hotel-Automation-System.git
cd Hotel-Automation-System
```

### 2. Install Dependencies

```bash
pip install requests
```

### 3. Configure API Key

Set your API key as an environment variable.

**Windows PowerShell:**
```powershell
$env:HOTEL_API_KEY="your_api_key"
```

### 4. Run the Application

```bash
python hotel_manager.py
```

## Business Value

This project demonstrates how automation can improve hotel operations by reducing repetitive manual tasks, improving room allocation, coordinating housekeeping and maintenance, and supporting faster guest communication.

## Learning Outcomes

- REST API integration and authentication
- Event-driven automation
- Python scripting and error handling
- Business workflow automation
- Real-world problem-solving

## Author

**Anjali Atawadkar**

GitHub: [AtawadkarAnjali](https://github.com/AtawadkarAnjali)

---

*Developed as a practical hotel operations automation project.*
