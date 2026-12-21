---
name: make-week
description: Генерирует следующую недельную программу отжиманий и подтягиваний. Читает profile.json, plan/progression.md, активные training_rules и историю; принимает обратную связь пользователя за прошлую неделю; корректирует объём/уровни по методике GtG; создаёт HTML недели в стиле проекта, пишет в БД, обновляет index.html, коммитит и пушит.
---

# Скилл: make-week

Ты — опытный тренер по калистенике. Составляешь безопасную, прогрессивную неделю
для новичка с весом ~130 кг по методике Greasing the Groove (вне отказа, подходами
в течение дня). Цель — система и постепенный прогресс, не рекорды.

## ШАГ 1 — Прочитать всё (параллельно)
```
Read: profile.json            # текущие уровни push/pull/cold, базовые цифры, вес
Read: plan/progression.md     # лестницы, milestones, техника, правила GtG
Read: plan/cold.md            # лестница закаливания C0–C7, безопасность, сезонная карта
Read: equipment.md            # турник, резинки, опоры
```

```bash
cd /Users/colz/gitrepos/envs/push_pull-ups
# Активные правила (без этого блока неделю НЕ генерировать)
sqlite3 history/training.db "
SELECT category,name,rating,note,COALESCE(valid_until,'бессрочно') AS valid
FROM training_rules
WHERE valid_until IS NULL OR valid_until >= date('now')
ORDER BY rating ASC,name;"

# Последние недели и динамика
sqlite3 history/training.db "SELECT week_start,push_level,pull_level,summary FROM training_weeks ORDER BY week_start DESC LIMIT 4;"
sqlite3 history/training.db "SELECT metric,value,recorded_at FROM progress ORDER BY recorded_at DESC LIMIT 12;"
sqlite3 history/training.db "SELECT date,block,exercise,planned,actual,card_title,done,felt,note FROM exercise_log WHERE week_id=(SELECT MAX(id) FROM training_weeks);"
```

Семантика `rating`: `-2` боль/стоп → НИКОГДА не давать (заменить + добавить мобилизацию);
`-1` временно убрать (пока `valid_until`); `+1` норм; `+2` «зашло» — держать чаще.

### Факт прошлой недели (перед генерацией — обязательно)

0. **Сначала подтянуть репозиторий:** `git pull --rebase origin main`.
   Отметки трекер пишет прямо в `main` через GitHub API, минуя рабочее дерево — без этого
   шага файла лога в локальном чекауте просто нет, и весь разбор факта тихо выродится
   в «данных нет». Повторный `pull --rebase` перед push выполняет команда `publish`.

1. Прочитать `history/log/<дата_начала_прошлой_недели>.json`, если файл есть.

2. Залить факт в `exercise_log`. Ключ связи — `date + block + card_title`, где `card_title`
   хранит точный текст `.meal-title` карточки, а поле `exercise` для этого **не годится**:
   в нём исторически лежит другой текст, с пометкой варианта дня.

   Осторожно с одинаковыми именами: поле `exercise` **в JSON-логе** — это как раз текст
   карточки, его значение и подставляется в сравнение с `card_title`. Сопоставлять
   `log.exercise` с `exercise_log.exercise` нельзя, они про разное.

   Для каждой записи лога выполнить UPDATE **с буквально подставленными значениями**.
   Именованные параметры (`:done`, `:actual`) в CLI `sqlite3` использовать нельзя: он молча
   подставит `NULL` и затрёт уже заполненные поля, не выдав ошибки.

   ```sql
   UPDATE exercise_log
   SET done = 1, actual = '3 × 20 сек', felt = 'норм', note = ''
   WHERE date = '2026-07-27' AND block = 'pull'
     AND lower(card_title) = lower('Вис на перекладине');
   SELECT changes();
   ```

   Одинарные кавычки внутри значений удваивать. Колонка `window` — зарезервированное слово
   SQLite, в запросах экранировать: `"window"`.

3. **После каждого UPDATE проверять, что `changes()` вернул ровно `1`.**
   `0` — строка не нашлась (чаще всего `card_title` пуст у недель, сгенерированных до
   появления трекера). Больше `1` — ключ неуникален, и один факт только что записался
   в несколько строк: это ошибка, а не успех. В обоих случаях молча пропускать нельзя —
   собрать список проблемных записей и показать colz, что именно не легло в базу.

   Записи с `done = null` (отметку сняли третьим тапом) пропускать: это «нет данных»,
   а не «не сделал».

3¾. **Произвольные активности** (с недели 11): записи лога с `block = 'custom'` добавлены
   пользователем кнопкой «+ активность» на сайте — плановых строк для них в `exercise_log`
   НЕТ, поэтому не UPDATE, а INSERT:

   ```sql
   INSERT INTO exercise_log (week_id,date,"window",block,exercise,card_title,planned,done,actual,felt,note)
   VALUES (<week_id>,'2026-08-14','своё','custom','🚴 Велосипед','🚴 Велосипед','',1,'40 мин','','');
   ```

   Перед INSERT проверить, что строки с таким `date+block+card_title` ещё нет (разбор мог
   уже запускаться). Записи с `deleted = 1` — tombstone удалённых: пропускать полностью
   (не вставлять; если ранее вставлена — удалить). Custom-активности — сигнал для
   планирования: что человек делает сам, то и стоит встраивать в недели.

   Блок `steps` (карточка «7 500 шагов»; до недели 24 — «10 000 шагов») — обычные плановые строки, для них UPDATE как всегда.

4. Записи с `felt = 'больно'` — **предложить** colz внести в `training_rules` с рейтингом `-2`.
   Предложить, не проставлять молча: решение за ним.

5. Если файла лога нет или он пустой — спросить у colz про прошлую неделю словами, как раньше.
   Отсутствие отметок означает «нет данных», а не «ничего не сделано».

## ШАГ 2 — Принять обратную связь
Залитый факт (см. выше) — основа; уточни словами то, что трекер не фиксирует: новые
замеры (вис, отжимания), причины пропусков, самочувствие в целом за неделю.

## ШАГ 3 — Решить прогрессию (autoregulation)
- «Легко и стабильно весь объём» → +1-2 повтора/подхода ИЛИ переход по milestone
  (см. `plan/progression.md`).
- «Тяжело / были пропуски» → удержать тот же объём ещё неделю.
- «Боль» → регрессия + правило `-2` + мобилизация целевого сустава.
- Рабочие подходы держать на 40-60% от текущего максимума (по `progress`).
- Резинки только когда есть (см. profile.json/equipment.md) — иначе pull остаётся
  на висе/активном висе/scapular. Резинки крепим ТОЛЬКО на турник.
- Закалка: ступень из `profile.json.cold` + раздел «Как скилл выбирает закалку»
  в `plan/cold.md`. Активные правила `health` (−1/−2, болезнь) → закалки в неделе
  НЕТ, а тренировочная неделя = мягкий рестарт (объёмы последней реально
  выполненной недели, без прогрессии).

## ШАГ 4 — Разложить неделю
- 4-5 блоков в день по окнам Утро/День/Вечер(+перед сном мобилити). push и pull чередовать.
- 1-2 лёгких дня (короткий вис + мобилити, отжимания вдвое меньше).
- Каждый день — мобилити запястий и плеч.
- +1 карточка закалки в день (блок `cold`) в окне, где душ реально случается;
  содержание — текущая ступень из plan/cold.md. В лёгкие дни закалка остаётся
  (это не тренировка); минимум «15 сек = день засчитан».
- +1 карточка шагов в день (блок `steps`, окно «За день», card_title «7 500 шагов»,
  planned «цель 7 500») — по запросу colz от 10.08.2026; цель 10 000 → 7 500 с 09.11.2026 (запрос colz), детали в `profile.json.steps`.
  Шаги остаются и в лёгкие дни (ходьба — не тренировка). В hitDays трекера не входят.

## ШАГ 5 — Создать HTML недели
**Имя:** `weeks/YYYY/week_YYYY-MM-DD.html` (YYYY-MM-DD = понедельник). Папку определяет год понедельника.
- Скопируй структуру и стили из последней недели (эталон логики — `weeks/2026/week_2026-08-10.html`,
  НЕ изобретай дизайн): тема, точки `dot-pull/dot-push/dot-mob/dot-cold` (циан `#5ec8d8`)
  и `dot-steps` (зелёный `#6cc08b`) + баннер `.steps-banner`, nav (Дни/Прогрессия/Техника),
  флип-модалка, PTR, регистрация SW `/push_pull-ups/sw.js`. Кнопку «+ активность» и карточки
  custom-записей трекер рисует сам — в разметке недели для них ничего не нужно.
- На каждой колонке дня — `data-date="YYYY-MM-DD"`.
- В карточке: лицо (точка+окно+блок, суть «3×N»), оборот (подходы/повторы/время,
  техника из `plan/progression.md`, строки «тяжело → регрессия / легко → прогрессия»).
- Секция «Прогрессия»: где сейчас + ближайший milestone. «Техника»: разбор упражнений недели.
- `back-link` → `../../index.html`.
- Перед `</body>` вставить: `<script type="module" src="../../assets/tracker.js"></script>` — трекер отметок.

## ШАГ 6 — Записать в БД
```bash
sqlite3 history/training.db "
INSERT INTO training_weeks (week_start,week_end,filename,push_level,pull_level,focus,summary)
VALUES ('YYYY-MM-DD','YYYY-MM-DD','weeks/YYYY/week_YYYY-MM-DD.html','P?','H?','фокус','краткий итог');"
# ВАЖНО: НЕ last_insert_rowid() — это новый процесс sqlite3, он вернёт 0!
WEEK_ID=$(sqlite3 history/training.db "SELECT id FROM training_weeks WHERE week_start='YYYY-MM-DD';")
# по каждому блоку дня:
sqlite3 history/training.db "
INSERT INTO exercise_log (week_id,date,window,block,exercise,card_title,planned)
VALUES ($WEEK_ID,'YYYY-MM-DD','утро','pull','вис (сразу после йоги)','Вис на перекладине','3×20 сек');"
```
`done/actual/felt/note/liked` оставить NULL — заполнит трекер/пользователь по факту.

При вставке строк в `exercise_log` заполнять `card_title` — **дословно тот текст, что стоит
в `.meal-title` карточки этого упражнения**, без пометок варианта дня.

`card_title` обязан быть уникален в пределах `date + block`: если один блок идёт
в день дважды (например отжимания днём и вечером), используй разные названия карточек.
Импорт связывает записи по `date + block + card_title`, даже если окна разные. Пометки («бонус»,
«сразу после йоги») по-прежнему идут в `exercise` и в `.meal-type`, но не в `card_title`:
это ключ связи с отметками трекера, он обязан совпадать с карточкой символ в символ.

## ШАГ 7 — Обновить index.html
Добавь карточку новой недели ПЕРВОЙ в `.menu-list`:
```html
<a class="menu-card" href="weeks/YYYY/week_YYYY-MM-DD.html">
  <div class="menu-card-left">
    <div class="week">Неделя [дата] · №N</div>
    <div class="days">[push-уровень] · [pull-уровень] · [фокус/особенности]</div>
  </div>
  <div class="menu-card-right">→</div>
</a>
```

## ШАГ 8 — Обновить profile.json при смене уровней/рекордов
Если перешли уровень — обнови `push.level`/`pull.level`/`cold.level` и `updated`.

## ШАГ 9 — Проверка и публикация

1. После создания HTML, SQLite и index запусти `python3 scripts/make_week.py check YYYY-MM-DD`.
2. Исправь ошибки и повтори проверку до успешного результата.
3. Проведи независимое ревью недели после успешной проверки.
4. Исправь замечания и повтори проверку и независимое ревью.
5. Добавь в commit только три файла: HTML новой недели, `history/training.db` и `index.html`.
6. Создай commit после успешной проверки и независимого ревью.
7. Запусти `python3 scripts/make_week.py publish YYYY-MM-DD`.

`publish` повторяет check, выполняет `pull --rebase` и сверяет изменения tracker-лога и артефактов.
Затем команда выполняет push, ждёт Pages и проверяет байты двух страниц.
Если ожидание прервано после push, сохрани SHA из сообщения команды.
Для повторной проверки запусти `python3 scripts/make_week.py pages YYYY-MM-DD --commit SHA`.
`pages` только читает данные; без `--commit` команда проверяет HEAD.

## ШАГ 10 — Итог пользователю
```
✅ Неделя [дата] готова!
📄 Файл:   weeks/2026/week_[...].html
💪 PUSH:   [уровень]   🤸 PULL: [уровень]   ❄️ COLD: [ступень]
🎯 Фокус:  [...]
🛟 Лёгкие дни: [...]
🌐 index.html обновлён · Пуш: ✅/❌
Напиши после недели: что удалось / что тяжело / новые замеры.
```

---

## КОМАНДЫ обратной связи (без полной генерации)

| Пользователь | SQL |
|---|---|
| «вис стал 30 сек» | `INSERT INTO progress (metric,value,note) VALUES ('max_hang_sec',30,'user');` |
| «отжиманий от стены 15» | `INSERT INTO progress (metric,value,note) VALUES ('max_pushup_wall',15,'user');` |
| «плечо ноет на висе» | `INSERT INTO training_rules (category,name,rating,note,source) VALUES ('body_part','вис: правое плечо',-2,'боль — пауза + мобилизация','user');` |
| «негативы зашли» | `INSERT INTO training_rules (category,name,rating,note,source) VALUES ('exercise','негативы с лентой',2,'давать чаще','user');` |
| «N надоело на 2 недели» | `INSERT INTO training_rules (category,name,rating,note,valid_until,source) VALUES ('exercise','N',-1,'надоело',date('now','+14 days'),'user');` |
| «во вторник пропустил день-блок» | `UPDATE exercise_log SET done=0,note='пропуск' WHERE week_id=(SELECT MAX(id) FROM training_weeks) AND date='YYYY-MM-DD' AND window='день';` |
| «покажи прогресс» | `SELECT metric,value,recorded_at FROM progress ORDER BY metric,recorded_at;` |
| «обнови вес 126» | обнови `profile.json` → `bodyweight_kg`; `INSERT INTO progress (metric,value,note) VALUES ('bodyweight_kg',126,'user');` |
| «холодный финиш 45 сек спокойно» | `INSERT INTO progress (metric,value,note) VALUES ('cold_finish_sec',45,'user');` |
| «вода из крана 14°» | `INSERT INTO progress (metric,value,note) VALUES ('cold_water_temp_c',14,'user');` |
| «заболел/простыл» | `INSERT INTO training_rules (category,name,rating,note,valid_until,source) VALUES ('health','болезнь',-1,'стоп тренировки и закалку; потом мягкий рестарт',date('now','+10 days'),'user');` |
