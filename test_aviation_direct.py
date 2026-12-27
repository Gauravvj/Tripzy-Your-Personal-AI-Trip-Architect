
import os
import requests
from dotenv import load_dotenv

load_dotenv()

API_KEY = (
    os.getenv("AVIATION_STACK_API_KEY")
    or os.getenv("AVIATIONSTACK_API_KEY")
)

params = {
    "access_key": API_KEY,
    "dep_iata": "DEL",
    "arr_iata": "BOM",
    "limit": 10
}

response = requests.get(
    "https://api.aviationstack.com/v1/flights",
    params=params,
    timeout=30
)

print("STATUS:", response.status_code)

data = response.json()

if "error" in data:
    print("ERROR:", data["error"])
else:
    print("TOTAL MATCHING RECORDS:",
          data.get("pagination", {}).get("total"))

    for flight in data.get("data", []):
        print("\nAirline:", flight.get("airline", {}).get("name"))
        print("Flight:", flight.get("flight", {}).get("iata"))
        print("Departure:", flight.get("departure", {}).get("iata"))
        print("Arrival:", flight.get("arrival", {}).get("iata"))
        print("Status:", flight.get("flight_status"))
