"""
Pydantic схемы для API WARLORD RP.
"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field, validator


# ---------- Регистрация ----------
class RegisterRequest(BaseModel):
    telegram_id: int
    telegram_username: str
    password: str
    country_name: str

    @validator("password")
    def _check_password(cls, v: str) -> str:
        if len(v) < 6:
            raise ValueError("Пароль должен быть не менее 6 символов")
        return v


class RegisterResponse(BaseModel):
    user_id: int
    telegram_id: int
    country_name: str
    status: str
    message: str


# ---------- Логин ----------
class LoginRequest(BaseModel):
    telegram_id: int
    password: str


class LoginResponse(BaseModel):
    user_id: int
    telegram_id: int
    role: str
    country_name: str | None
    is_confirmed: bool
    token: str


# ---------- Страна ----------
class CountryOut(BaseModel):
    id: int
    name: str
    status: str
    population: int
    population_capacity: int
    budget: float
    income_daily: float
    expenses_daily: float
    army_infantry: int
    army_light_vehicles: int
    army_heavy_wheeled: int
    army_artillery: int
    army_drones: int
    army_navy: int
    stability: float
    happiness: float
    war_support: float
    tax_level: str
    settlements_json: list[Any] = []
    industry_json: list[Any] = []
    research_json: list[Any] = []
    resources_json: list[Any] = []

    class Config:
        from_attributes = True


# ---------- Топы ----------
class TopEntry(BaseModel):
    country: str
    value: float | int


class TopOut(BaseModel):
    id: int
    name: str
    field: str
    order_type: str
    items: list[TopEntry] = []


class TopCreate(BaseModel):
    name: str
    field: str
    order_type: str = "desc"

    @validator("order_type")
    def _check_order(cls, v: str) -> str:
        if v not in ("asc", "desc"):
            raise ValueError("order_type должен быть 'asc' или 'desc'")
        return v


# ---------- Пользователи ----------
class UserOut(BaseModel):
    id: int
    telegram_id: int
    telegram_username: str
    role: str
    country_name: str | None
    is_confirmed: bool
    created_at: str

    class Config:
        from_attributes = True


class CountryEdit(BaseModel):
    field: str
    value: str


class CountryCreate(BaseModel):
    name: str
    status: str = "active"
    population: int = 120
    population_capacity: int = 0
    budget: float = 100000.0
    income_daily: float = 0.0
    expenses_daily: float = 0.0
    army_infantry: int = 50
    army_light_vehicles: int = 0
    army_heavy_wheeled: int = 0
    army_artillery: int = 0
    army_drones: int = 0
    army_navy: int = 0
    stability: float = 70.0
    happiness: float = 50.0
    war_support: float = 50.0
    tax_level: str = "Средний"
    ruler: str = ""
    party: str = ""
    ideology: str = ""
    color: str = ""
    ruler_user_id: int | None = None
    flag_file_id: str = ""
