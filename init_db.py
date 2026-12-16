import sys
sys.path.insert(0, r'C:\Users\PC\Desktop\snoser-codex-deploy-bot-to-railway.app')
import sqlite3
from bot.config import DATABASE_PATH

conn = sqlite3.connect(DATABASE_PATH)
conn.row_factory = sqlite3.Row
conn.execute("PRAGMA journal_mode=WAL")

# Проверяем текущие страны
cur = conn.execute("SELECT * FROM countries")
countries = cur.fetchall()
print("Всего стран:", len(countries))
for c in countries:
    print("ID:", c["id"], "Название:", c["name"], "Статус:", c["status"])

if len(countries) == 0:
    countries_data = [
        ("Россия", "active", 144000000, 1000000, 1000000, 1000000, 1000000, 1000000, 1000000, 1000000, 70, 50, 50, "Средний", "Путин", "Единая Россия", "Единство", "#FF0000", ""),
        ("США", "active", 330000000, 2000000, 2000000, 2000000, 2000000, 2000000, 2000000, 2000000, 80, 60, 60, "Средний", "Байден", "Демократы", "Свобода", "#FF0000", ""),
        ("Китай", "active", 1400000000, 1500000, 1500000, 1500000, 1500000, 1500000, 1500000, 1500000, 85, 70, 70, "Средний", "Си Цзиньпин", "ККК", "Единство", "#FF0000", ""),
        ("Германия", "active", 83000000, 500000, 500000, 500000, 500000, 500000, 500000, 500000, 85, 60, 60, "Средний", "Шольц", "ХДС/ХСС", "Единство", "#000000", ""),
        ("Франция", "active", 67000000, 400000, 400000, 400000, 400000, 400000, 400000, 400000, 75, 50, 50, "Средний", "Макрон", "Вперёд! Республика!", "Единство", "#0000FF", ""),
        ("Китай", "active", 1400000000, 1500000, 1500000, 1500000, 1500000, 1500000, 1500000, 1500000, 85, 70, 70, "Средний", "Си Цзиньпин", "ККК", "Единство", "#FF0000", ""),
        ("Индия", "active", 1380000000, 2000000, 2000000, 2000000, 2000000, 2000000, 2000000, 2000000, 80, 60, 60, "Средний", "Моди", "Бхаратия Д janata", "Единство", "#FF9933", ""),
        ("Япония", "active", 125000000, 1500000, 1500000, 1500000, 1500000, 1500000, 1500000, 1500000, 80, 60, 60, "Средний", "Кисида", "ЛДП", "Единство", "#BC002D", ""),
        ("Италия", "active", 60000000, 1000000, 1000000, 1000000, 1000000, 1000000, 1000000, 1000000, 70, 50, 50, "Средний", "Драги", "Демократическая партия", "Единство", "#009246", ""),
    ]

    for c in countries_data:
        cur.execute("""
            INSERT INTO countries (
                name, status, population, population_capacity, budget,
                income_daily, expenses_daily, army_infantry, army_light_vehicles,
                army_heavy_wheeled, army_artillery, army_drones, army_navy,
                stability, happiness, war_support, tax_level, ruler, party,
                ideology, color, flag_file_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, c)
        conn.commit()
        print("Страна", c[0], "добавлена с ID:", cur.lastrowid)

cur = conn.execute("SELECT id, name, status FROM countries")
countries = cur.fetchall()
print("\nВсе страны:")
for c in countries:
    print("ID:", c["id"], "Название:", c["name"], "Статус:", c["status"])

conn.close()
print("\nГотово! Страны добавлены.")