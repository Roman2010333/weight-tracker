
from datetime import datetime, date
from tempfile import TemporaryDirectory
import os

import pytest

# Создаём временную папку для тестовой базы данных
test_folder = TemporaryDirectory()

old_instance = os.environ.get("WEIGHT_TRACKER_INSTANCE")
os.environ["WEIGHT_TRACKER_INSTANCE"] = test_folder.name

try:
    from app import (
        app,
        db,
        calculate_bmi,
        get_bmi_status,
        calculate_goal_progress,
        calculate_weight_change,
        WeightRecord
    )
finally:
    if old_instance is None:
        os.environ.pop("WEIGHT_TRACKER_INSTANCE", None)
    else:
        os.environ["WEIGHT_TRACKER_INSTANCE"] = old_instance


# Закрываем базу данных после завершения тестов

@pytest.fixture(scope="session", autouse=True)
def cleanup():
    yield

    with app.app_context():
        db.session.remove()
        db.engine.dispose()

    test_folder.cleanup()


# Проверка расчёта ИМТ

def test_bmi_normal():
    assert calculate_bmi(75, 180) == 23.1


def test_bmi_high():
    assert calculate_bmi(105, 185.2) == 30.6


def test_bmi_zero_height():
    assert calculate_bmi(75, 0) is None


# Проверка категории ИМТ

def test_bmi_normal_status():
    assert get_bmi_status(23.1) == "Нормальная масса тела"


def test_bmi_high_status():
    assert get_bmi_status(30.6) == "Ожирение"


# Проверка прогресса достижения цели

def test_goal_weight_loss():
    result = calculate_goal_progress(85, 75, 82)
    assert result == (30.0, 7.0, False)


def test_goal_weight_gain():
    result = calculate_goal_progress(60, 70, 65)
    assert result == (50.0, 5.0, False)


def test_goal_reached():
    result = calculate_goal_progress(85, 75, 75)
    assert result == (100.0, 0.0, True)


def test_goal_same_weight():
    result = calculate_goal_progress(75, 75, 77)
    assert result == (0.0, 2.0, False)


# Проверка статистики изменения веса

def test_weight_change_week():
    records = [
        WeightRecord(weight=80, date=datetime(2026, 11, 20)),
        WeightRecord(weight=79, date=datetime(2026, 11, 23)),
        WeightRecord(weight=78, date=datetime(2026, 11, 26))
    ]

    result = calculate_weight_change(
        records, 7, date(2026, 11, 26)
    )

    assert result == -2.0


def test_weight_change_month():
    records = [
        WeightRecord(weight=85, date=datetime(2026, 10, 20)),
        WeightRecord(weight=82, date=datetime(2026, 11, 1)),
        WeightRecord(weight=80, date=datetime(2026, 11, 15)),
        WeightRecord(weight=78, date=datetime(2026, 11, 26))
    ]

    result = calculate_weight_change(
        records, 30, date(2026, 11, 26)
    )

    assert result == -4.0


def test_weight_change_not_enough_data():
    records = [
        WeightRecord(weight=80, date=datetime(2026, 11, 26))
    ]

    result = calculate_weight_change(
        records, 7, date(2026, 11, 26)
    )

    assert result is None
