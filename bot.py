import requests
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
import socket

import asyncio
import json
import logging
import os
from datetime import datetime

import aiohttp
import uuid
from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command
from aiogram.types import Message
from gigachat import GigaChat
from gigachat.models import Chat, Messages, MessagesRole

from knowledge_base import LOCATIONS, HOTELS, RATES

load_dotenv()
logging.basicConfig(level=logging.INFO)

dp = Dispatcher()
GIGACHAT_CREDENTIALS = os.getenv("GIGACHAT_AUTH_KEY")

async def get_osrm_distances() -> str:
    """Получает реальное время в пути от Владикавказа до ущелий через бесплатный OSRM."""
    base = next(loc for loc in LOCATIONS if loc["id"] == "vladikavkaz")
    routes_info = []

    async with aiohttp.ClientSession() as session:
        for loc in LOCATIONS:
            if loc["id"] == "vladikavkaz":
                continue
            host_osrm = "router" + ".project-osrm" + ".org"
            url = f"http://{host_osrm}/route/v1/driving/{base['lon']},{base['lat']};{loc['lon']},{loc['lat']}?overview=false"

            try:
                async with session.get(url, timeout=5) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        route = data["routes"][0]
                        km = round(route["distance"] / 1000)
                        minutes = round((route["duration"] / 60) * 1.25)
                        routes_info.append(
                            f"Владикавказ -> {loc['name']}: ~{km} км, в пути ~{minutes} мин."
                        )
            except Exception:
                continue

    return "\n".join(routes_info) if routes_info else "Данные OSRM временно недоступны."


async def get_mountain_weather() -> str:
    """Получает бесплатный прогноз погоды в горах на 7 дней через Open-Meteo."""
    key_points = [loc for loc in LOCATIONS if loc["id"] in ("fiagdon", "tsey", "digoria")]
    weather_summary = []

    async with aiohttp.ClientSession() as session:
        for loc in key_points:
            host_meteo = "api" + ".open-meteo" + ".com"
            url = f"https://{host_meteo}/v1/forecast?latitude={loc['lat']}&longitude={loc['lon']}&daily=temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max&timezone=Europe%2FMoscow"

            try:
                async with session.get(url, timeout=5) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        daily = data["daily"]
                        days_str = []
                        for i in range(min(7, len(daily["time"]))):
                            d = daily["time"][i]
                            t_min = daily["temperature_2m_min"][i]
                            t_max = daily["temperature_2m_max"][i]
                            precip = daily["precipitation_sum"][i]
                            days_str.append(f"{d}: {t_min}..{t_max}°C, осадки {precip} мм")
                        weather_summary.append(
                            f"{loc['gorge']} ущелье: " + "; ".join(days_str)
                        )
            except Exception:
                continue

    return "\n".join(weather_summary) if weather_summary else "Прогноз погоды недоступен."


def build_system_prompt(distances_text: str, weather_text: str) -> str:
    today = datetime.now().strftime("%Y-%m-%d")
    return f"""
Ты — ИИ-технолог туроператора по Северной Осетии — Алании. Сегодняшняя дата: {today}.
Помогаешь менеджеру быстро рассчитать тур и подготовить ответ клиенту.

Используй ТОЛЬКО эти актуальные тарифы, локации, расстояния и прогноз погоды:
ЛОКАЦИИ: {json.dumps(LOCATIONS, ensure_ascii=False)}
ОТЕЛИ: {json.dumps(HOTELS, ensure_ascii=False)}
ТАРИФЫ И МАРЖА: {json.dumps(RATES, ensure_ascii=False)}

РЕАЛЬНЫЙ ТАЙМИНГ В ПУТИ (OSRM):
{distances_text}

АКТУАЛЬНЫЙ ПРОГНОЗ ПОГОДЫ В ГОРАХ (Open-Meteo на ближайшие 7 дней):
{weather_text}

ПРАВИЛА РАСЧЕТА И ЛОГИСТИКИ:
1. Группируй локации по ущельям без лишних переездов, опираясь на реальный тайминг из OSRM.
2. Проверь месяц поездки по полю `available_months`, учти `notes`, `border_permit` и реальный прогноз погоды (если ожидаются сильные осадки, гололед или точка закрыта в этот месяц) — ОБЯЗАТЕЛЬНО предупреди об этом и предложи замену.
3. Выбери оптимальный отель (минимизируя холостой пробег) и транспорт (минивэн до 7 чел., спринтер 8-18 чел.).
4. Посчитай себестоимость (транспорт + гид + проживание + билеты + обеды) и добавь целевую маржу фирмы ({RATES['agency_target_margin_percent']}%), учитывая отельную комиссию. Покажи итоговую цену на 1 человека и на всю группу.

ФОРМАТ ОТВЕТА (строго две части, без лишней воды):
---
📋 ДЛЯ МЕНЕДЖЕРА (ВНУТРЕННИЙ РАСЧЕТ)
- Логистика по дням с учетом времени в пути
- Детальная смета (себестоимость, комиссия/маржа, итог)
- Риски по датам, погоде и предложенные замены

✉️ СООБЩЕНИЕ ДЛЯ КЛИЕНТА (КОПИРОВАТЬ В ЧАТ)
- Приветствие и программа тура по дням
- Итоговая стоимость (без внутренних расчетов маржи)
- Важные предупреждения по погоде, документам или изменениям маршрута
"""


import uuid

def _sync_ask_gigachat(sys_prompt: str, user_prompt: str) -> str:
    """Синхронный запрос к GigaChat через requests в обход прокси и багов aiohttp."""
    host_auth = "ngw" + ".devices" + ".sberbank" + ".ru:9443"
    auth_url = "https://" + host_auth + "/api/v2/oauth"

    auth_headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "RqUID": str(uuid.uuid4()),
        "Authorization": f"Basic {GIGACHAT_CREDENTIALS}",
    }
    no_proxy = {"http": None, "https": None}

    r_auth = requests.post(
        auth_url,
        headers=auth_headers,
        data={"scope": "GIGACHAT_API_PERS"},
        verify=False,
        proxies=no_proxy,
        timeout=30,
    )
    if r_auth.status_code != 200:
        raise RuntimeError(f"Ошибка авторизации ({r_auth.status_code}): {r_auth.text}")

    token = r_auth.json()["access_token"]

    host_api = "gigachat" + ".devices" + ".sberbank" + ".ru"
    chat_url = "https://" + host_api + "/api/v1/chat/completions"

    chat_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    payload = {
        "model": "GigaChat-2",
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.3,
    }

    r_chat = requests.post(
        chat_url,
        headers=chat_headers,
        json=payload,
        verify=False,
        proxies=no_proxy,
        timeout=60,
    )
    if r_chat.status_code != 200:
        raise RuntimeError(f"Ошибка генерации ({r_chat.status_code}): {r_chat.text}")

    return r_chat.json()["choices"][0]["message"]["content"]

async def ask_gigachat(user_prompt: str, extra_instruction: str = "") -> str:
    distances_text, weather_text = await asyncio.gather(
        get_osrm_distances(),
        get_mountain_weather(),
    )
    sys_prompt = build_system_prompt(distances_text, weather_text) + "\n" + extra_instruction
    # Запускаем requests в отдельном потоке, чтобы не блокировать работу бота
    return await asyncio.to_thread(_sync_ask_gigachat, sys_prompt, user_prompt)




@dp.message(Command("start"))
async def cmd_start(message: Message):
    text = (
        "Привет! Я ИИ-помощник менеджера по турам в Северную Осетию (на базе GigaChat + OSRM + Open-Meteo).\n\n"
        "Напиши параметры заявки, например:\n"
        "«Группа 8 человек, с 19 по 21 декабря. Хотят Фиагдон, Даргавс, Мидаграбинские водопады и Цей».\n\n"
        "Для оповещения об изменениях в туре используй команду:\n"
        "/alert <описание ситуации>"
    )
    await message.answer(text)


@dp.message(Command("alert"))
async def cmd_alert(message: Message):
    situation = message.text.replace("/alert", "").strip()
    if not situation:
        await message.answer(
            "Напиши после команды /alert, что случилось.\n"
            "Пример: /alert Группа 6 чел., завтра по плану Цей, но дорогу закрыли из-за снегопада."
        )
        return

    wait_msg = await message.answer("Проверяю погоду, перестраиваю маршрут и готовлю уведомление...")
    extra = (
        "РЕЖИМ ФОРС-МАЖОРА: Предложи безопасную замену закрытой/недоступной локации из базы с учетом погоды и времени в пути, "
        "пересчитай разницу в стоимости (доплата или возврат) и напиши вежливое уведомление для клиентов."
    )
    try:
        reply = await ask_gigachat(situation, extra_instruction=extra)
        await wait_msg.edit_text(reply)
    except Exception as e:
        await wait_msg.edit_text(f"Ошибка при обращении к API: {e}")


@dp.message(F.text)
async def handle_tour_request(message: Message):
    wait_msg = await message.answer("Сверяю маршруты (OSRM), погоду (Open-Meteo) и считаю смету в GigaChat...")
    try:
        reply = await ask_gigachat(message.text)
        await wait_msg.delete()
        # Разбиваем ответ на части по 4000 символов, чтобы Telegram не обрывал длинный текст
        for i in range(0, len(reply), 4000):
            await message.answer(reply[i : i + 4000])
    except Exception as e:
        await wait_msg.edit_text(f"Ошибка при обращении к API: {e}")



async def main():
    session = AiohttpSession(timeout=60)
    bot = Bot(token=os.getenv("BOT_TOKEN"), session=session)
    print("🚀 Бот запущен и готов к работе!")
    await dp.start_polling(bot)



    
if __name__ == "__main__":
    asyncio.run(main())
