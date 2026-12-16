import sys
sys.path.insert(0, r'C:\Users\PC\Desktop\snoser-codex-deploy-bot-to-railway.app')
import sqlite3
from bot.config import DATABASE_PATH

conn = sqlite3.connect(DATABASE_PATH)
conn.row_factory = sqlite3.Row
conn.execute("PRAGMA journal_mode=WAL")

cur = conn.execute("SELECT * FROM countries")
countries = cur.fetchall()
print("Всего стран:", len(countries))
for c in countries:
    print("ID:", c["id"], "Название:", c["name"], "Статус:", c["status"])

if len(countries) == 0:
    cur.execute("""
        INSERT INTO countries (
            name, status, population, population_capacity, budget,
            income_daily, expenses_daily, army_infantry, army_light_vehicles,
            army_heavy_wheeled, army_artillery, army_drones, army_navy,
            stability, happiness, war_support, tax_level, ruler, party,
            ideology, color, flag_file_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            "Россия", "active", 1000000, 1000000,
            1000000, 100000, 50000,
            100000, 10000, 5000, 1000, 1000, 5000,
            70.0, 50.0, 50.0,
            "Средний", "Путин", "Единая Россия",
            "Единство", "#FF0000", ""
        ))
        conn.commit()
        print("Страна Россия добавлена с ID:", cur.lastrowid)

cur = conn.execute("SELECT id, name, status FROM countries")
countries = cur.fetchall()
print("\nВсе страны:")
for c in countries:
    print("ID:", c["id"], "Название:", c["name"], "Статус:", c["status"])

conn.close()
print("Готово! Страна добавлена.")