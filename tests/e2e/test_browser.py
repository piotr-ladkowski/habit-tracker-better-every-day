from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests.conftest import A_EMAIL, B_EMAIL

pytestmark = pytest.mark.e2e

MAIN_PAGES = [
    "/",
    "/habits",
    "/goals",
    "/dashboard",
    "/calendar",
    "/analytics",
    "/review",
    "/seasons",
    "/challenges",
    "/settings",
    "/help",
    "/more",
    "/habits/new",
    "/guide",
]


def create_habit(page, live, name="Medytacja", **extra):
    page.goto(f"{live.url}/habits/new")
    page.get_by_label("Nazwa", exact=False).first.fill(name)
    page.locator("input[name=minimum_text]").fill("1 minuta")
    page.locator("form[action='/habits'] button[type=submit]").first.click()
    page.wait_for_url(lambda u: "/habits/new" not in u)


def test_create_log_and_undo_a_habit_with_honest_state(make_page, live):
    page = make_page()
    create_habit(page, live)
    page.goto(f"{live.url}/")
    row = page.locator("li.habit", has_text="Medytacja")
    expect(row).to_be_visible()
    expect(row).to_have_attribute("data-save", "idle")
    row.get_by_role("button", name="Wykonane").click()
    row = page.locator("li.habit", has_text="Medytacja")
    expect(row.locator(".save-msg")).to_contain_text("Zapisano")
    expect(row).to_have_attribute("data-save", "saved")
    expect(row.get_by_role("button", name="Wykonane")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#today-summary")).to_contain_text("1 z 1")
    page.reload()  # really persisted, not just painted
    row = page.locator("li.habit", has_text="Medytacja")
    expect(row.get_by_role("button", name="Wykonane")).to_have_attribute("aria-pressed", "true")
    row.get_by_role("button", name="Cofnij").click()
    expect(page.locator("li.habit", has_text="Medytacja").locator(".save-msg")).to_contain_text(
        "Cofnięto"
    )
    assert not make_page.problems, "\n".join(make_page.problems)


def test_minimum_is_a_first_class_one_tap_action(make_page, live):
    page = make_page()
    create_habit(page, live, "Spacer")
    page.goto(f"{live.url}/")
    row = page.locator("li.habit", has_text="Spacer")
    row.get_by_role("button", name="Minimum").click()
    row = page.locator("li.habit", has_text="Spacer")
    expect(row.get_by_role("button", name="Minimum")).to_have_attribute("aria-pressed", "true")


def test_failed_save_is_visible_and_retry_recovers_without_double_writing(make_page, live):
    page = make_page()
    create_habit(page, live, "Czytanie")
    page.goto(f"{live.url}/")
    calls = {"n": 0}

    def drop_first(route):
        calls["n"] += 1
        if calls["n"] == 1:
            route.abort("failed")
        else:
            route.continue_()

    page.route("**/entries/*", drop_first)
    row = page.locator("li.habit", has_text="Czytanie")
    row.get_by_role("button", name="Wykonane").click()
    row = page.locator("li.habit", has_text="Czytanie")
    expect(row).to_have_attribute("data-save", "failed")
    expect(row.locator(".save-msg")).to_contain_text("Nic nie zapisano")
    retry = row.get_by_role("button", name="Ponów")
    expect(retry).to_be_visible()
    retry.click()
    row = page.locator("li.habit", has_text="Czytanie")
    expect(row).to_have_attribute("data-save", "saved")
    assert calls["n"] == 2


def test_stale_tab_gets_a_clear_conflict_instead_of_overwriting(make_page, live):
    one = make_page()
    create_habit(one, live, "Woda")
    one.goto(f"{live.url}/")
    two = make_page()
    two.goto(f"{live.url}/")
    one.locator("li.habit", has_text="Woda").get_by_role("button", name="Minimum").click()
    expect(one.locator("li.habit", has_text="Woda")).to_have_attribute("data-save", "saved")
    # the second tab still believes the habit is unlogged
    two.locator("li.habit", has_text="Woda").get_by_role("button", name="Wykonane").click()
    row = two.locator("li.habit", has_text="Woda")
    expect(row.locator(".save-msg")).not_to_contain_text("Zapisano.")
    expect(row.get_by_role("button", name="Minimum")).to_have_attribute(
        "aria-pressed", "true"
    )  # shows the truth


def test_expired_access_session_never_swaps_a_login_page_into_the_row(make_page, live):
    page = make_page()
    create_habit(page, live, "Joga")
    page.goto(f"{live.url}/")
    page.route(
        "**/entries/*",
        lambda r: r.fulfill(
            status=200,
            content_type="text/html",
            body="<html><body>Sign in to Cloudflare Access</body></html>",
        ),
    )
    page.locator("li.habit", has_text="Joga").get_by_role("button", name="Wykonane").click()
    row = page.locator("li.habit", has_text="Joga")
    expect(row).to_have_attribute("data-save", "failed")
    expect(page.locator("body")).not_to_contain_text("Sign in to Cloudflare Access")


@pytest.mark.parametrize("path", MAIN_PAGES)
def test_every_page_renders_without_console_errors_csp_violations_or_overflow(
    make_page, live, path
):
    page = make_page()
    create_habit(page, live, "Stały nawyk")
    page.goto(f"{live.url}{path}")
    page.wait_for_load_state("networkidle")
    overflow = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, f"horizontal overflow of {overflow}px on {path}"
    assert page.locator("h1").count() >= 1
    assert not make_page.problems, "\n".join(make_page.problems)


def test_charts_render_under_the_strict_csp(make_page, live):
    page = make_page()
    create_habit(page, live, "Wykres")
    page.goto(f"{live.url}/")
    page.locator("li.habit", has_text="Wykres").get_by_role("button", name="Wykonane").click()
    for path in ("/analytics", "/dashboard"):
        page.goto(f"{live.url}{path}")
        page.wait_for_load_state("networkidle")
        expect(page.locator("canvas[data-chart]").first).to_be_visible()
        page.wait_for_function("document.querySelector('canvas[data-chart]').__chart !== undefined")
    assert not make_page.problems, "\n".join(make_page.problems)


def test_theme_switch_applies_and_persists(make_page, live):
    page = make_page()
    page.goto(f"{live.url}/settings")
    page.locator("select[name=theme]").select_option("dark")
    page.get_by_role("button", name="Zapisz").first.click()
    page.wait_for_load_state("networkidle")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.goto(f"{live.url}/")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
    assert bg != "rgb(255, 255, 255)"


def test_system_theme_follows_the_os_preference(make_page, live):
    page = make_page(scheme="dark")
    page.goto(f"{live.url}/")
    bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
    r, g, b = (int(x) for x in bg[bg.index("(") + 1 : -1].split(",")[:3])
    assert (r + g + b) / 3 < 80, bg


def test_keyboard_only_logging_with_a_visible_focus_ring(make_page, live):
    page = make_page()
    create_habit(page, live, "Klawiatura")
    page.goto(f"{live.url}/")
    btn = page.locator("li.habit", has_text="Klawiatura").get_by_role("button", name="Wykonane")
    btn.focus()
    outline = page.evaluate(
        "(() => { const s = getComputedStyle(document.activeElement); "
        "return [s.outlineStyle, s.outlineWidth, s.boxShadow]; })()"
    )
    assert outline[0] != "none" and outline[1] != "0px" or outline[2] != "none", outline
    page.keyboard.press("Enter")
    expect(page.locator("li.habit", has_text="Klawiatura")).to_have_attribute("data-save", "saved")


def test_touch_targets_are_large_enough_on_phones(make_page, live, profile):
    if profile != "mobile":
        pytest.skip("phone-only check")
    page = make_page()
    create_habit(page, live, "Palec")
    page.goto(f"{live.url}/")
    box = (
        page.locator("li.habit", has_text="Palec")
        .get_by_role("button", name="Wykonane")
        .bounding_box()
    )
    assert box["height"] >= 44 and box["width"] >= 44, box
    nav = page.locator("nav[aria-label] a:visible").first.bounding_box()
    assert nav["height"] >= 44, nav


def test_update_goal_and_compare_shared_progress_with_the_other_person(make_page, live, today):
    ala = make_page(A_EMAIL)
    ala.goto(f"{live.url}/goals/new")
    ala.locator("#title").fill("Przebiec 5 km")
    ala.locator("#kind").select_option("numeric")
    ala.locator("#initial_value").fill("0")
    ala.locator("#target_value").fill("5")
    ala.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    ala.locator("input[name=visibility][value=shared]").check()
    ala.locator("form button[type=submit]").first.click()
    ala.wait_for_url("**/goals/*")
    ala.locator("#pv").fill("2,5")
    ala.locator("#goal-progress form button[type=submit]").click()
    expect(ala.locator("progress.meter").first).to_have_attribute("value", "50")
    bartek = make_page(B_EMAIL)
    bartek.goto(f"{live.url}/goals")
    expect(bartek.get_by_text("Przebiec 5 km")).to_be_visible()
    assert not make_page.problems, "\n".join(make_page.problems)


def test_second_user_cannot_open_the_first_users_private_goal(make_page, live):
    ala = make_page(A_EMAIL)
    ala.goto(f"{live.url}/goals/new")
    ala.locator("#title").fill("Tajny cel Ali")
    ala.locator("#kind").select_option("binary")
    ala.locator("input[name=visibility][value=private]").check()
    ala.locator("form button[type=submit]").first.click()
    ala.wait_for_url("**/goals/*")
    url = ala.url
    bartek = make_page(B_EMAIL)
    resp = bartek.goto(url)
    assert resp.status == 404
    bartek.goto(f"{live.url}/goals")
    expect(bartek.locator("body")).not_to_contain_text("Tajny cel Ali")


def test_previous_periods_and_calendar_navigation(make_page, live):
    page = make_page()
    create_habit(page, live, "Historia")
    page.goto(f"{live.url}/calendar")
    page.get_by_role("link", name="Poprzedni").first.click()
    page.wait_for_load_state("networkidle")
    expect(page.locator("h1")).to_be_visible()
    page.goto(f"{live.url}/dashboard")
    page.wait_for_load_state("networkidle")
    for label in ("Poprzedni tydzień", "Ten miesiąc"):
        link = page.get_by_role("link", name=label)
        if link.count():
            link.first.click()
            page.wait_for_load_state("networkidle")
    assert not make_page.problems, "\n".join(make_page.problems)


def test_correct_a_past_day_from_the_calendar(make_page, live, today):
    page = make_page()
    page.goto(f"{live.url}/habits/new")
    page.get_by_label("Nazwa", exact=False).first.fill("Poprawka")
    page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")
    page.locator("input[name=start_date]").fill((today.replace(day=1)).isoformat())
    page.locator("form[action='/habits'] button[type=submit]").first.click()
    page.wait_for_url(lambda u: "/habits/new" not in u)
    yesterday = today.fromordinal(today.toordinal() - 1)
    if yesterday.month != today.month:
        pytest.skip("first day of the month: no earlier day in the same grid month")
    page.goto(f"{live.url}/?d={yesterday.isoformat()}")
    row = page.locator("li.habit", has_text="Poprawka")
    row.get_by_role("button", name="Wykonane").click()
    expect(page.locator("li.habit", has_text="Poprawka")).to_have_attribute("data-save", "saved")
