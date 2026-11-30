"""Planner timing/flags through Flask and the real isolated GTFS engine."""
import unittest
import time
from datetime import datetime, timedelta
from unittest.mock import patch
from tests.backend import test_release
from backend import release_api
from backend.services.transit_engine import TZ


class TripControlsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_release.ApiTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.client = self.fixture.client
        self.now = datetime(2026,11,9,23,tzinfo=TZ)
        clock = patch('backend.release_api.time.time', return_value=self.now.timestamp())
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def test_leave_now_uses_request_clock_and_chicago_timezone(self):
        before = int(time.time())
        with patch.object(self.fixture.engine, 'itinerary', wraps=self.fixture.engine.itinerary) as plan:
            response = self.client.get('/api/journeys?from=1&to=3&walking=1')
        self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(response.json['requested_at'], before)
        self.assertLessEqual(response.json['requested_at'], int(time.time()))
        self.assertEqual(response.json['timezone'], 'America/Chicago')
        self.assertNotIn('requested_departure_at', response.json)
        self.assertEqual(plan.call_args.kwargs, {'allow_walks': True, 'now': self.now})

    def test_future_milwaukee_departure_and_walking_flags_reach_engine(self):
        for walking in (False, True):
            departure = self.now + timedelta(minutes=30 + int(walking))
            with patch.object(self.fixture.engine, 'itinerary', wraps=self.fixture.engine.itinerary) as plan:
                response = self.client.get('/api/journeys', query_string={
                    'from': '1', 'to': '3', 'walking': str(int(walking)),
                    'depart_at': departure.isoformat()})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(plan.call_args.kwargs['allow_walks'], walking)
            self.assertEqual(plan.call_args.kwargs['now'].timestamp(), departure.timestamp())
            self.assertEqual(response.json['requested_departure_at'], int(departure.timestamp()))

    def test_switch_from_future_to_now_does_not_reuse_future_cache_entry(self):
        future = self.now + timedelta(minutes=30)
        with patch.object(self.fixture.engine, 'itinerary', wraps=self.fixture.engine.itinerary) as plan:
            scheduled = self.client.get('/api/journeys', query_string={
                'from': '1', 'to': '3', 'walking': '1', 'depart_at': future.isoformat()})
            before = int(time.time())
            immediate = self.client.get('/api/journeys?from=1&to=3&walking=1')
        self.assertEqual(scheduled.status_code, 200)
        self.assertEqual(immediate.status_code, 200)
        self.assertEqual(plan.call_count, 2, 'Leave now must not return the future departure cache entry')
        self.assertEqual(plan.call_args.kwargs, {'allow_walks': True, 'now': self.now})
        self.assertNotIn('requested_departure_at', immediate.json)
        self.assertGreaterEqual(immediate.json['requested_at'], before)
        self.assertLessEqual(immediate.json['requested_at'], int(time.time()))
        self.assertEqual(immediate.json['timezone'], 'America/Chicago')

    def test_invalid_time_and_unknown_stops_are_errors_not_routes(self):
        for args in ({'from': 'unknown', 'to': '3'},
                     {'from': '1', 'to': '3', 'depart_at': '2020-01-01T12:00:00-06:00'},
                     {'from': '1', 'to': '3', 'depart_at': '2030-01-01T12:00:00'},
                     {'from': '1', 'to': '3', 'depart_at': '2026-11-31T12:00:00-06:00'},
                     {'from': '1', 'to': '3', 'depart_at': ''},
                     [('from','1'),('to','3'),('depart_at',''),('depart_at',self.now.isoformat())]):
            response = self.client.get('/api/journeys', query_string=args)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn('legs', response.json)
        for extra in ({'arrive_by': self.now.isoformat()}, {'arrive_by': '', 'depart_at': self.now.isoformat()}):
            response = self.client.get('/api/journeys', query_string={'from':'1','to':'3',**extra})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json['code'], 'arrive_by_unsupported')

    def test_leave_now_leading_walk_remains_valid_until_latest_start(self):
        engine = self.fixture.engine
        with engine.connect(readonly=False) as c:
            c.execute("INSERT INTO stops VALUES('4','Near origin','43.0001','-88')")
        start = datetime(2026,11,10,0,5,tzinfo=TZ)
        self.clock.return_value = start.timestamp()
        path = '/api/journeys?from=4&to=2&walking=1'
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        result = response.json
        self.assertEqual([leg['type'] for leg in result['legs']], ['walk','bus'])
        self.assertEqual(result['departure'], int(start.timestamp()))
        cutoff = result['legs'][1]['departure'] - result['legs'][0]['duration_seconds']
        self.assertEqual(result['latest_start_at'], cutoff)
        self.assertEqual(result['valid_until'], cutoff)
        self.assertGreater(result['valid_until'], result['departure'])
        self.assertEqual(self.client.get('/api/journeys?from=4&to=2').json['status'], 'no_route')
        future = self.client.get(
            '/api/journeys', query_string={'from':'4','to':'2','walking':'1',
                                          'depart_at':(start+timedelta(minutes=1)).isoformat()})
        self.assertEqual(future.status_code, 200)
        self.assertEqual(future.json['valid_until'], cutoff)

        original = engine.itinerary
        def delayed(*args, **kwargs):
            result = original(*args, **kwargs)
            self.clock.return_value = cutoff
            return result
        with patch.object(engine, 'itinerary', side_effect=delayed):
            expired = self.client.get('/api/journeys', query_string={'from':'4','to':'2','walking':'1','depart_at':start.isoformat()})
        self.assertEqual(expired.status_code, 409)
        self.assertEqual(expired.json['code'], 'journey_expired')
        self.assertNotIn('legs', expired.json)

    def test_coverage_boundary_distinguishes_no_connection_and_prior_service_day(self):
        path = '/api/journeys?from=1&to=2'
        no_service = datetime(2026,11,10,12,tzinfo=TZ)
        self.clock.return_value = no_service.timestamp()
        self.assertEqual(self.client.get(path).json['status'], 'no_route')
        outside = no_service+timedelta(days=1)
        unavailable = self.client.get(path+'&depart_at='+outside.isoformat())
        self.assertEqual(unavailable.status_code, 503)
        self.assertEqual(unavailable.json['code'], 'timetable_outside_coverage')
        self.assertEqual(unavailable.json['coverage_end'], '20261110')

        last_full_window = datetime(2026,11,10,15,59,59,tzinfo=TZ)
        self.clock.return_value = last_full_window.timestamp()
        self.assertEqual(self.client.get(path).json['status'], 'no_route')
        self.clock.return_value += 1
        self.assertEqual(self.client.get(path).json['code'], 'timetable_outside_coverage')

        with self.fixture.engine.connect(readonly=False) as c:
            c.execute("DELETE FROM calendar_dates WHERE date='20261110'")
        self.clock.return_value = datetime(2026,11,10,0,5,tzinfo=TZ).timestamp()
        overnight = self.client.get(path)
        self.assertEqual(overnight.status_code, 200)
        self.assertEqual(overnight.json['legs'][0]['service_date'], '20261109')

    def test_failures_have_distinct_codes(self):
        path = '/api/journeys?from=1&to=2'
        with patch.object(release_api, '_journey_slots') as slots:
            slots.acquire.return_value = False
            self.assertEqual(self.client.get(path).json['code'], 'planner_busy')
        for error, status, code in [(TimeoutError(),504,'journey_timeout'),(OSError(),503,'timetable_unavailable')]:
            with patch.object(self.fixture.engine, 'itinerary', side_effect=error):
                response = self.client.get(path)
            self.assertEqual(response.status_code, status)
            self.assertEqual(response.json['code'], code)
