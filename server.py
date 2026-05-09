#!/usr/bin/env python3
"""
flights-mcp — MCP server that exposes Google Flights search via fast-flights.

Usage:
    python3 server.py
"""

import logging
import sys
import traceback
from typing import Optional

from mcp.server.fastmcp import FastMCP

from fast_flights import FlightQuery, Passengers, create_query, get_flights, fetch_flights_html
from fast_flights.parser import parse

logger = logging.getLogger("flights-mcp")
logging.basicConfig(stream=sys.stderr, level=logging.DEBUG, format="%(name)s: %(message)s")

mcp = FastMCP("Google Flights")

VALID_SEAT_CLASSES = ("economy", "premium-economy", "business", "first")
VALID_TRIP_TYPES = ("one-way", "round-trip")


def _fmt_time(t) -> str:
    if not t or not isinstance(t, (list, tuple)):
        return "??:??"
    h = t[0] if len(t) > 0 and t[0] is not None else 0
    m = t[1] if len(t) > 1 and t[1] is not None else 0
    return f"{h:02d}:{m:02d}"


def _fmt_date(d) -> str:
    if not d or not isinstance(d, (list, tuple)) or len(d) < 3:
        return "????-??-??"
    return f"{d[0]:04d}-{d[1]:02d}-{d[2]:02d}"


def _fmt_duration(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h}h {m}m" if h else f"{m}m"


def _fmt_carbon(grams) -> str:
    if not grams or not isinstance(grams, (int, float)):
        return "unknown"
    if grams >= 1000:
        return f"{grams / 1000:.1f} kg CO₂"
    return f"{grams} g CO₂"


@mcp.tool()
def search_flights(
    from_airport: str,
    to_airport: str,
    departure_date: str,
    return_date: str = "",
    trip_type: str = "one-way",
    seat_class: str = "economy",
    adults: int = 1,
    children: int = 0,
    infants_in_seat: int = 0,
    infants_on_lap: int = 0,
    max_stops: Optional[int] = None,
    currency: str = "USD",
    max_results: int = 10,
) -> str:
    """Search Google Flights for available flights. Scrapes live results from Google Flights.

    IMPORTANT usage notes:
    - Use one-way searches by default. Only use round-trip if the user explicitly asks for it.
    - Dates MUST be in the future (today is dynamic — do not hardcode).
    - If a search fails with a parsing error, it usually means Google returned an unusual page layout. Try ONE retry, then report the error to the user — do NOT keep retrying with different airports or parameters.
    - This tool scrapes Google Flights and can occasionally fail due to page structure changes. This is not fixable by changing search parameters.

    Args:
        from_airport: Departure airport IATA code (e.g. "SFO", "JFK", "LAX").
        to_airport: Arrival airport IATA code (e.g. "NRT", "LHR", "ORD").
        departure_date: Departure date as YYYY-MM-DD. Must be in the future.
        return_date: Return date as YYYY-MM-DD. Only provide this for round-trip searches.
        trip_type: "one-way" (default) or "round-trip". Use one-way unless user asks for round-trip.
        seat_class: One of "economy" (default), "premium-economy", "business", "first".
        adults: Number of adult passengers (default 1).
        children: Number of child passengers (default 0).
        infants_in_seat: Number of infants in own seat (default 0).
        infants_on_lap: Number of lap infants (default 0).
        max_stops: Filter by stops: 0 = nonstop only, 1 = max 1 stop, None = any number of stops (default).
        currency: 3-letter currency code like "USD" (default), "EUR", "GBP".
        max_results: Max results to return (default 10). Use 5 for quick lookups.
    """
    # --- Validate inputs ---
    if seat_class not in VALID_SEAT_CLASSES:
        return f"Invalid seat_class '{seat_class}'. Must be one of: {', '.join(VALID_SEAT_CLASSES)}"

    if trip_type not in VALID_TRIP_TYPES:
        return f"Invalid trip_type '{trip_type}'. Must be one of: {', '.join(VALID_TRIP_TYPES)}"

    if trip_type == "round-trip" and not return_date:
        return "return_date is required for round-trip flights."

    total_pax = adults + children + infants_in_seat + infants_on_lap
    if total_pax > 9:
        return f"Too many passengers ({total_pax}). Maximum is 9."
    if total_pax < 1:
        return "Must have at least 1 passenger."
    if infants_on_lap > adults:
        return "Must have at least one adult per infant on lap."

    try:
        # Build flight queries
        flight_queries = [
            FlightQuery(
                date=departure_date,
                from_airport=from_airport.upper(),
                to_airport=to_airport.upper(),
            )
        ]
        if trip_type == "round-trip" and return_date:
            flight_queries.append(
                FlightQuery(
                    date=return_date,
                    from_airport=to_airport.upper(),
                    to_airport=from_airport.upper(),
                )
            )

        query = create_query(
            flights=flight_queries,
            seat=seat_class,
            trip=trip_type,
            passengers=Passengers(
                adults=adults,
                children=children,
                infants_in_seat=infants_in_seat,
                infants_on_lap=infants_on_lap,
            ),
            currency=currency,
            max_stops=max_stops,
        )

        # Fetch HTML and parse separately so we can log on failure.
        html = fetch_flights_html(query)
        logger.debug("Got HTML response: %d bytes", len(html))
        results = parse(html)

        if not results:
            return f"No flights found from {from_airport.upper()} to {to_airport.upper()} on {departure_date}."

        # Format output
        lines = [
            f"## Flights: {from_airport.upper()} → {to_airport.upper()} on {departure_date}",
        ]
        if trip_type == "round-trip":
            lines[0] += f" (return {return_date})"
        lines.append(f"**{seat_class.title()}** · {currency} · {total_pax} passenger{'s' if total_pax != 1 else ''}")
        lines.append("")

        for i, flight in enumerate(results[:max_results], 1):
            airlines_str = ", ".join(flight.airlines) if flight.airlines else "Unknown"
            price_str = f"${flight.price:,}" if isinstance(flight.price, (int, float)) else "N/A"
            lines.append(f"### {i}. {price_str} — {airlines_str}")

            for j, leg in enumerate(flight.flights, 1):
                dep = f"{_fmt_date(leg.departure.date)} {_fmt_time(leg.departure.time)}"
                arr = f"{_fmt_date(leg.arrival.date)} {_fmt_time(leg.arrival.time)}"
                dur = _fmt_duration(leg.duration) if isinstance(leg.duration, (int, float)) else "?"
                from_code = getattr(leg.from_airport, 'code', '?')
                to_code = getattr(leg.to_airport, 'code', '?')
                lines.append(
                    f"  **Leg {j}:** {from_code} → {to_code} · "
                    f"{dep} – {arr} · {dur}"
                )
                if leg.plane_type:
                    lines.append(f"  Aircraft: {leg.plane_type}")

            try:
                if flight.carbon:
                    parts = []
                    if flight.carbon.emission:
                        parts.append(f"This flight: {_fmt_carbon(flight.carbon.emission)}")
                    if flight.carbon.typical_on_route:
                        parts.append(f"Typical: {_fmt_carbon(flight.carbon.typical_on_route)}")
                    if parts:
                        lines.append(f"  Carbon: {' · '.join(parts)}")
            except Exception:
                pass

            lines.append("")

        shown = min(len(results), max_results)
        if len(results) > max_results:
            lines.append(f"_Showing {shown} of {len(results)} results._")

        return "\n".join(lines)

    except (IndexError, KeyError, TypeError) as e:
        tb = traceback.format_exc()
        html_info = f"HTML length: {len(html)} bytes, first 500 chars: {html[:500]}" if 'html' in locals() else "No HTML fetched"
        logger.error("Parsing error for %s→%s on %s:\n%s\n%s", from_airport, to_airport, departure_date, tb, html_info)
        return (
            f"Parsing error: Google Flights returned an unexpected page structure. "
            f"This is a transient issue with the scraper, not a problem with the search parameters. "
            f"You can retry once, but if it fails again, tell the user the search is temporarily unavailable.\n\n"
            f"Debug: {type(e).__name__}: {e}\n{tb}"
        )
    except Exception as e:
        tb = traceback.format_exc()
        logger.error("Unexpected error for %s→%s on %s:\n%s", from_airport, to_airport, departure_date, tb)
        return f"Error searching flights: {type(e).__name__}: {e}\n{tb}"


if __name__ == "__main__":
    mcp.run()
