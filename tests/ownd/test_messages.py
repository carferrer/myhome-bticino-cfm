import datetime
import inspect
import random
from unittest.mock import patch

import pytest

from ownd import message as m


@pytest.mark.parametrize("frame,cls", [
    ("*0*1*11##", m.OWNScenarioEvent), ("*1*0*11##", m.OWNLightingEvent),
    ("*1*1000#1*11##", m.OWNLightingEvent), ("*2*1*11##", m.OWNAutomationEvent),
    ("*4*103*#1##", m.OWNHeatingEvent), ("*5*15*#1##", m.OWNAlarmEvent),
    ("*9*1*1##", m.OWNAuxEvent), ("*#13**16*1*2*3##", m.OWNGatewayEvent),
    ("*15*1*11##", m.OWNCENEvent), ("*17*1*1##", m.OWNSceneEvent),
    ("*#18*51*113*200##", m.OWNEnergyEvent),
    ("*25*21#1*21##", m.OWNCENPlusEvent), ("*25*31#1*31##", m.OWNDryContactEvent),
    ("*1001*1*11##", m.OWNEvent),
])
def test_event_families_and_properties(frame, cls):
    event = m.OWNMessage.parse(frame)
    assert isinstance(event, cls)
    assert str(event) == repr(event) == frame
    for name, _ in inspect.getmembers(cls, lambda value: isinstance(value, property)):
        getattr(event, name)


@pytest.mark.parametrize("what", range(35))
def test_light_status_reports(what):
    event = m.OWNMessage.parse(f"*1*{what}*11#4#15##")
    assert event.unique_id == "1-11#4#15"
    assert event.event_content["what"] == what
    assert event.is_on == (None if what >= 32 else 0 < what < 32)


@pytest.mark.parametrize("dimension,values,attr,expected", [
    (1, "150", "brightness", 50), (4, "100*0", "brightness", 0),
    (2, "1*2*3", "timer", 3723), (5, "3", "pir_sensitivity", 3),
    (6, "321", "illuminance", 321), (7, "0*1*2", "motion_timeout", datetime.timedelta(seconds=62)),
])
def test_light_dimensions(dimension, values, attr, expected):
    assert getattr(m.OWNMessage.parse(f"*#1*11*{dimension}*{values}##"), attr) == expected


@pytest.mark.parametrize("status", [0, 1, 2, 10, 11, 12, 13, 14])
def test_shutter_states(status):
    event = m.OWNMessage.parse(f"*#2*11*10*{status}*0*0*0##")
    assert event.current_position == 0
    assert event.is_opening is (status in [1, 11, 13])
    assert event.is_closing is (status in [2, 12, 14])


@pytest.mark.parametrize("what", [0, 1, 20, 21, 103, 203, 303, 102, 202, 302, 210, 211, 215, 2101, 2201, 110, 111, 115, 1101, 1201, 310, 311, 315, 23001, 13001, 999])
def test_climate_mode_reports(what):
    event = m.OWNMessage.parse(f"*4*{what}*#1##")
    assert event.zone == 1 and event.unique_id == "4-1"
    assert event.mode in (None, "off", "cool", "heat", "auto")


@pytest.mark.parametrize("dimension,values,attr,expected", [
    (0, "0055", "main_temperature", 5.5), (0, "1055", "main_temperature", -5.5),
    (12, "1020", "local_set_temperature", -2), (14, "0205", "set_temperature", 20.5),
    (13, "02", "local_offset", 2), (13, "12", "local_offset", -2),
    (13, "4", "local_offset", 0), (60, "60", "main_humidity", 60),
])
def test_climate_dimensions(dimension, values, attr, expected):
    assert getattr(m.OWNMessage.parse(f"*#4*1*{dimension}*{values}##"), attr) == expected


@pytest.mark.parametrize("cooling,heating", [(0, 0), (1, 0), (0, 1), (6, 5), (5, 6), (9, 0)])
def test_valves_do_not_override_each_other(cooling, heating):
    event = m.OWNMessage.parse(f"*#4*1*19*{cooling}*{heating}##")
    assert event.is_active() == (event.is_cooling() or event.is_heating())


@pytest.mark.parametrize("what", list(range(19)) + [26, 27, 31])
def test_alarm_reports(what):
    for where in ("*", "#1", "11", "1"):
        event = m.OWNMessage.parse(f"*5*{what}*{where}##")
        assert event.is_alarm == (what in [12, 15, 16, 17, 31])


@pytest.mark.parametrize("what", range(11))
def test_aux_reports(what):
    event = m.OWNMessage.parse(f"*9*{what}*1##")
    assert event.state_code == what and event.is_on is (what == 1)


@pytest.mark.parametrize("dimension,values", [
    (0, "12*34*56*001"), (0, "12*34*56"), (1, "01*04*12*2026"),
    (10, "192*0*2*1"), (11, "255*255*255*0"), (12, "0*3*80*1*12*55"),
    (15, "6"), (16, "1*2*3"), (19, "1*2*3*4"),
    (22, "12*34*56*001*01*04*12*2026"), (23, "1*2*3"), (24, "1*2*3"),
])
def test_gateway_reports(dimension, values):
    event = m.OWNMessage.parse(f"*#13**{dimension}*{values}##")
    assert isinstance(event, m.OWNGatewayEvent)
    assert event.event_content["dimension"] == dimension


class LeapDay(datetime.date):
    @classmethod
    def today(cls):
        return cls(2024, 2, 29)


class NextYear(datetime.date):
    @classmethod
    def today(cls):
        return cls(2025, 2, 28)


def test_leap_year_history_and_future_requests():
    with patch.object(m.datetime, "date", LeapDay):
        assert str(m.OWNEnergyCommand.get_hourly_consumption("51", LeapDay(2024, 2, 28))) == "*#18*51*511#2#28##"
        assert m.OWNEnergyCommand.get_hourly_consumption("51", LeapDay(2024, 3, 1)) is None
        assert m.OWNEnergyCommand.get_hourly_consumption("51", LeapDay(2022, 1, 1)) is None
    with patch.object(m.datetime, "date", NextYear):
        event = m.OWNMessage.parse("*#18*51*511#2#29*25*100##")
        assert event.daily_consumption["date"] == NextYear(2024, 2, 29)


@pytest.mark.parametrize("month,year,dimension", [(1, 2025, 513), (12, 2025, 513), (1, 2024, 514), (12, 2024, 514)])
def test_energy_history_infers_year(month, year, dimension):
    with patch.object(m.datetime, "date", NextYear):
        event = m.OWNMessage.parse(f"*#18*51*{dimension}#{month}*1*42##")
        assert event.daily_consumption == {"date": NextYear(year, month, 1), "value": 42}


@pytest.mark.parametrize("factory,args,expected", [
    (m.OWNLightingCommand.status, ("11#4#15",), "*#1*11#4#15##"),
    (m.OWNLightingCommand.get_brightness, ("11",), "*#1*11*1##"),
    (m.OWNLightingCommand.get_pir_sensitivity, ("11",), "*#1*11*5##"),
    (m.OWNLightingCommand.get_illuminance, ("11",), "*#1*11*6##"),
    (m.OWNLightingCommand.get_motion_timeout, ("11",), "*#1*11*7##"),
    (m.OWNLightingCommand.switch_on, ("11", 2.0), "*1*1#2*11##"),
    (m.OWNLightingCommand.switch_off, ("11",), "*1*0*11##"),
    (m.OWNLightingCommand.set_brightness, ("11", 50), "*#1*11*#1*150*0##"),
    (m.OWNLightingCommand.flash, ("11", 1.5), "*1*22*11##"),
    (m.OWNAutomationCommand.status, ("11",), "*#2*11##"),
    (m.OWNAutomationCommand.raise_shutter, ("11",), "*2*1*11##"),
    (m.OWNAutomationCommand.lower_shutter, ("11",), "*2*2*11##"),
    (m.OWNAutomationCommand.stop_shutter, ("11",), "*2*0*11##"),
    (m.OWNAutomationCommand.set_shutter_level, ("11", 50), "*#2*11*#11#001*50##"),
    (m.OWNHeatingCommand.status, ("#0",), "*#4*#0##"),
    (m.OWNHeatingCommand.get_temperature, ("1",), "*#4*1*0##"),
    (m.OWNHeatingCommand.set_temperature, (1, 22.0, "heat"), "*#4*#1*#14*0220*1##"),
    (m.OWNHeatingCommand.turn_off, (1,), "*4*303*#1##"),
    (m.OWNHeatingCommand.set_mode, ("#0#1", "auto"), "*4*311*#0#1##"),
    (m.OWNAVCommand.receive_video, (1,), "*7*0*4001*##"),
    (m.OWNAVCommand.close_video, (), "*7*9**##"),
    (m.OWNEnergyCommand.start_sending_instant_power, ("71#0", 60), "*#18*71#0*#1200#1*60##"),
    (m.OWNEnergyCommand.get_partial_daily_consumption, ("51",), "*#18*51*54##"),
    (m.OWNEnergyCommand.get_partial_monthly_consumption, ("51",), "*#18*51*53##"),
    (m.OWNEnergyCommand.get_monthly_consumption, ("51", 2026, 12), "*#18*51*52#26#12##"),
    (m.OWNEnergyCommand.get_total_consumption, ("51",), "*#18*51*51##"),
    (m.OWNDryContactCommand.status, ("31",), "*#25*31##"),
])
def test_command_wire_vectors(factory, args, expected):
    command = factory(*args)
    assert str(command) == expected and command.is_valid
    assert command.is_command or command.is_request


@pytest.mark.parametrize("utc,offset", [(datetime.datetime(2026, 1, 1, 23, 30, tzinfo=datetime.timezone.utc), "001"), (datetime.datetime(2026, 7, 1, 23, 30, tzinfo=datetime.timezone.utc), "002")])
def test_gateway_clock_uses_target_zone_and_dst(utc, offset):
    class Frozen(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)
    with patch.object(m.datetime, "datetime", Frozen):
        full = m.OWNGatewayCommand.set_datetime_to_now("Europe/Madrid")
        date = m.OWNGatewayCommand.set_date_to_today("Europe/Madrid")
        time = m.OWNGatewayCommand.set_time_to_now("Europe/Madrid")
    assert full._datetime.day == date._date.day == 2
    assert full._datetime.hour == time._time.hour == (0 if offset == "001" else 1)
    assert f"*{offset}*" in str(full)


@pytest.mark.parametrize("frame", [None, b"*1*1*11##", "", "*1*1*11##\n", "*1*1*11##*1*0*11##", "*1*1*11#4##", "*#4*1*0*9999##", "*#18*51*52#26#99*100##", "*98*9##", "*#1*11*5*99##", "*#4*1*19*##", "*#25*31*1*1##", "*#18*1*113*1##"])
def test_malformed_frames_are_rejected(frame):
    assert m.OWNMessage.parse(frame) is None


def test_deterministic_corrupted_frames_do_not_escape_parser():
    rng = random.Random(42)
    base = "*#18*51*52#26#12*1234##"
    for _ in range(500):
        data = list(base)
        for _ in range(rng.randrange(1, 6)):
            data[rng.randrange(len(data))] = rng.choice("*#0123456789x\r\n")
        event = m.OWNMessage.parse("".join(data))
        if event is not None:
            assert event.is_valid
            event.event_content


@pytest.mark.parametrize("frame", [None, "*#13**#0*99##", "*#13**#22*99##", "*1*1*11##\n", "*1*1*11##*1*0*11##"])
def test_direct_raw_command_parser_rejects_bad_payloads(frame):
    assert m.OWNCommand.parse(frame) is None


def test_numeric_reports_can_have_leading_zeroes():
    humidity = m.OWNMessage.parse("*#4*1*60*060##")
    assert humidity.main_humidity == 60
    event = m.OWNMessage.parse("*#18*51*511#1#1*01*100##")
    assert event.hourly_consumption["value"] == 100


@pytest.mark.parametrize("year,month,what", [(2025, 1, 59), (2025, 2, 59), (2024, 1, 510), (2024, 2, 510), (2024, 12, 510), (2023, 12, None), (2025, 3, None)])
def test_daily_query_uses_calendar_year(year, month, what):
    with patch.object(m.datetime, "date", NextYear):
        command = m.OWNEnergyCommand.get_daily_consumption("51", year, month)
    if what is None:
        assert command is None
    else:
        assert str(command) == f"*18*{what}#{month}*51##"


def test_daily_history_rejects_bad_dates_without_partial_event():
    with patch.object(m.datetime, "date", NextYear):
        assert m.OWNMessage.parse("*#18*51*513#2*29*100##") is None
        assert m.OWNMessage.parse("*#18*51*514#2*30*100##") is None
        event = m.OWNMessage.parse("*#18*51*514#2*29*100##")
    assert event.daily_consumption == {"date": datetime.date(2024, 2, 29), "value": 100}
