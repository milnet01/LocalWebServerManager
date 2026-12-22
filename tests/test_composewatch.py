"""When Docker is asked, by itself (LWSM-1628 §§ 4.5 and 4.6).

`tests/test_controller.py` drives the same rules through the controller; here are
the ones it could only reach by timing.
"""

from __future__ import annotations

from pathlib import Path

from lwsm.compose import COMPOSE_SETTLE_SECONDS, Container
from lwsm.composewatch import ComposeWatch

SITE = Path("/srv/site")
SHOP = Path("/srv/shop")
WEB = Container(
    id="a" * 64,
    state="running",
    image="acme/site",
    ports=((8080, 80),),
    project="site",
    folder=str(SITE),
    oneoff=False,
)
FREE: frozenset[int | str] = frozenset()
HELD: frozenset[int | str] = frozenset({8080})


def watched() -> tuple[ComposeWatch, list[float]]:
    now = [100.0]
    return ComposeWatch(lambda: now[0]), now


def test_one_reading_is_out_at_a_time() -> None:
    watch, now = watched()
    watch.observe({SITE: HELD})
    number = watch.next_reading()
    assert number is not None
    now[0] += 60
    assert watch.next_reading() is None

    watch.answer(number, {SITE: ()})
    assert watch.next_reading() == number + 1


def test_a_changed_port_is_asked_about_at_once() -> None:
    watch, now = watched()
    watch.observe({SITE: HELD, SHOP: FREE})
    watch.answer(watch.next_reading() or 0, {SITE: (WEB,), SHOP: ()})
    now[0] += 1
    assert watch.next_reading() is None

    watch.observe({SITE: HELD, SHOP: frozenset({9000})})
    assert watch.next_reading() is not None


def test_a_timed_out_reading_is_asked_again_only_after_the_usual_wait() -> None:
    """§ 4.5: a Docker that hangs is not asked every second."""
    watch, now = watched()
    watch.observe({SITE: HELD})
    watch.next_reading()
    watch.timed_out()
    assert watch.undecided(SITE)
    now[0] += 4
    assert watch.next_reading() is None
    now[0] += 1
    assert watch.next_reading() is not None


def test_a_reading_answers_only_what_came_before_it() -> None:
    """The command ends while a reading is out: that reading does not settle it."""
    watch, _now = watched()
    watch.observe({SITE: HELD})
    early = watch.next_reading()
    assert early is not None
    watch.began(SITE)
    watch.ended(SITE, start=True)

    watch.answer(early, {SITE: (WEB,)})
    assert not watch.seen_since_began(SITE)
    assert not watch.seen_since_ended(SITE)
    assert watch.undecided(SITE)

    late = watch.next_reading()
    assert late is not None
    watch.answer(late, {SITE: (WEB,)})
    assert watch.seen_since_began(SITE) and watch.seen_since_ended(SITE)
    assert not watch.undecided(SITE)


def test_an_answer_changes_only_the_projects_it_was_asked_about() -> None:
    watch, _now = watched()
    watch.observe({SITE: HELD, SHOP: HELD})
    watch.answer(watch.next_reading() or 0, {SITE: (WEB,), Path("/srv/gone"): (WEB,)})
    assert watch.up(SITE)
    assert watch.undecided(SHOP)
    assert set(watch.paths()) == {SITE, SHOP}


def test_the_last_action_decides_whether_a_start_was_last() -> None:
    watch, _now = watched()
    watch.began(SITE)
    assert not watch.started(SITE), "a start its checks refuse is no Start"
    watch.ended(SITE, start=True)
    assert watch.started(SITE)
    watch.began(SITE)
    watch.ended(SITE, start=False)
    assert not watch.started(SITE)


def test_a_project_that_is_no_longer_compose_is_forgotten() -> None:
    watch, now = watched()
    watch.observe({SITE: HELD})
    watch.answer(watch.next_reading() or 0, {SITE: (WEB,)})
    watch.observe({})
    now[0] += 60
    assert watch.next_reading() is None
    assert not watch.up(SITE)


def test_a_held_port_to_ask_about_once_is_asked_about_twice() -> None:
    """INV-17: a script that does not run, whose port a stranger may keep."""
    watch, now = watched()

    def readings() -> int:
        sent = 0
        for _ in range(4):
            now[0] += 60
            number = watch.next_reading()
            if number is not None:
                watch.answer(number, {SITE: ()})
                sent += 1
        return sent

    watch.observe({SITE: HELD})
    assert readings() == 4
    watch.observe({SITE: HELD}, {SITE})
    assert watch.undecided(SITE), "its script has just ended"
    assert readings() == 2
    watch.observe({SITE: HELD}, {SITE})
    assert readings() == 0


def test_a_timeout_settles_only_those_with_nothing_known() -> None:
    """INV-21, and § 4.5 for the others."""
    watch, _now = watched()
    watch.observe({SITE: HELD, SHOP: HELD})
    watch.next_reading()
    watch.timed_out([SITE, Path("/srv/gone")])
    assert not watch.undecided(SITE)
    assert watch.undecided(SHOP)


def test_a_start_that_has_not_settled_is_asked_about_sooner_for_a_while() -> None:
    """INV-22. A Docker that hangs keeps the usual pace, and a start after that has
    its own few seconds."""
    watch, now = watched()
    watch.observe({SITE: HELD})
    watch.ended(SITE, start=True)
    watch.answer(watch.next_reading() or 0, {SITE: ()})
    assert watch.settling(SITE)
    assert watch.next_reading() is None
    now[0] += 1
    assert watch.next_reading() is not None

    watch.timed_out()
    now[0] += 1
    assert watch.settling(SITE)
    assert watch.next_reading() is None

    now[0] += COMPOSE_SETTLE_SECONDS
    assert not watch.settling(SITE)
    watch.ended(SITE, start=True)
    assert watch.settling(SITE)
