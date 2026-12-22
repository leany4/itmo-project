# Первый прогон сценариев в Google Antigravity

[Создать Gemini API key в Google AI Studio](https://aistudio.google.com/apikey) · [Скачать Google Antigravity или CLI](https://antigravity.google/download)

[Промпт для вставки](PROMPT.txt) уже содержит транскрипт автора, примеры сильных и слабых начал, требования к понятности и монтажу. На выходе три новых сценария, по два запасных захода на каждый и пометки, где искать картинки. Первый прогон можно сделать по одному тексту.

## Через приложение

1. Открой Google Antigravity и войди в личный Google-аккаунт. Для обычной локальной сессии можно использовать доступ по аккаунту.
2. Если хочешь использовать ключ, создай его или скопируй существующий в [Google AI Studio](https://aistudio.google.com/apikey). В настольном приложении версии 2.38.0 или новее открой **Settings → Models → API Keys**, вставь ключ в поле **Gemini API Key** и нажми **Relaunch**. Этот режим поддерживает локальные сессии личного аккаунта и учитывает расход по Gemini API. [Подключение ключа в приложении](https://antigravity.google/docs/models/)
3. В новой локальной сессии выбери доступную Gemini Pro, если она есть в списке. Вставь содержимое [PROMPT.txt](PROMPT.txt) одним сообщением. Для пробы сравни все три начала каждого текста со своим референсом. Проверь, понятно ли из первого кадра и первой фразы, что сейчас покажут.

## Через терминал на Mac

1. Установи Antigravity CLI по [инструкции для macOS](https://antigravity.google/download). Войди через `agy` один раз, если пользуешься обычным входом под Google-аккаунтом.
2. Для запуска с ключом добавь поле `"modelProvider": "gemini"` в корень `~/.gemini/antigravity-cli/settings.json`. Сохрани остальные поля. Если файл создаёшь впервые, всё содержимое может быть таким:

   ```json
   {
     "modelProvider": "gemini"
   }
   ```

   В терминале zsh введи ключ скрыто. Ключ остаётся в окружении этого терминала и не попадает в текст команды:

   ```zsh
   read -rs "GEMINI_API_KEY?Вставь Gemini API key и нажми Enter: "
   printf '\n'
   export GEMINI_API_KEY
   ```

   [Аутентификация Antigravity CLI через Gemini API](https://antigravity.google/docs/install/#using-a-gemini-api-key)

3. Из папки `leanya` запусти один прогон:

   ```sh
   bash reels-scenarios/antigravity/run.sh
   ```

   Для записи ответа в отдельный файл:

   ```sh
   bash reels-scenarios/antigravity/run.sh > "reels-scenarios/antigravity/reels-$(date +%Y%m%d-%H%M%S).md"
   ```

   По умолчанию используется модель, выбранная в CLI. Чтобы закрепить модель, узнай её ID через `agy models` и передай `--model ID` после имени скрипта. [Режим одного запроса в CLI](https://antigravity.google/docs/cli/headless/)

Если Google AI Studio не открывает страницу ключей, проверь [доступность по региону и аккаунту](https://aistudio.google.com/docs/available-regions). Если API отклоняет модель или запрос по лимиту, проверь доступную модель и квоту своего проекта. [Диагностика Gemini API](https://ai.google.dev/gemini-api/docs/troubleshooting)

## Варианты, мемы и редактура через API

Промпт для Димы Савелко включает три русские расшифровки и индекс 104 исходных роликов. В блок `<вброс_редактора>` можно вписать свою реплику или дать ссылку на картинку. Из папки `leanya` передай этот файл во флаге `--brief`, а сами видео — отдельными флагами `--reference-video`. [Промпт для Димы](PROMPT-DIMA-GEMINI.txt)

```sh
python3 reels-scenarios/antigravity/run_api.py \
  --model gemini-4-carbon --background --thinking medium --search \
  --brief-only --brief reels-scenarios/antigravity/PROMPT-DIMA-GEMINI.txt \
  --reference-video 'https://www.youtube.com/watch?v=927oeCPyGbQ' \
  --reference-video 'https://www.youtube.com/watch?v=QRTu-3gulCI' \
  --reference-video 'https://www.youtube.com/watch?v=GnFifXURyPs' \
  --output reels-scenarios/antigravity/dima-carbon-next.md
```

В `--reference-video` можно также передать путь к локальному MP4. Для встроенных файлов действует общий лимит размера запроса. Google Search помогает искать конкретные кадры и проверять технические факты. [Gemini 4 Carbon](https://aistudio.google.com/docs/models/gemini-4-carbon) · [Видео в Gemini API](https://aistudio.google.com/docs/video-understanding)

`run_api.py` запускает облачный Antigravity напрямую. При запуске в терминале он предложит скрытый ввод ключа Gemini. Для одного прогона из папки `leanya`:

```sh
python3 reels-scenarios/antigravity/run_api.py --search --output reels-scenarios/antigravity/reels-api.md
```

Флаг `--search` подключает Google Search. Для прогона вариантов можно передать отдельное задание через `--brief путь-к-файлу.txt`. В задании стоит назвать, что должна сделать картинка: развернуть слишком длинный список, исчезнуть из строки отчёта или появиться рядом с суммой. После поиска открой конкретные ссылки и проверь кадр. В брифе на финальную редактуру укажи, какая версия шутки остаётся, где срабатывает вставка и что менять в тексте. Передай предыдущий ответ через `--draft путь-к-ответу.md` и укажи новый файл в `--output`. [Antigravity с Google Search](https://aistudio.google.com/docs/antigravity-agent)

Для прямого запроса к Gemini передай `--model gemini-3.8-flash`:

```sh
python3 reels-scenarios/antigravity/run_api.py --model gemini-3.6-flash --thinking medium --output reels-scenarios/antigravity/reels-gemini.md
```

Когда квота Google Search исчерпана, ссылки можно собрать отдельно и передать в следующем `--brief` вместе с найденным кадром, его ролью и фразой для монтажа. Доступ к модели и Google Search проверяй по квотам проекта в AI Studio. [Gemini API](https://aistudio.google.com/docs/get-started) · [Квоты](https://aistudio.google.com/docs/rate-limits)

Прямой запрос получает текст потоком. Для фонового выполнения добавь `--background`, если оно доступно для модели. Скрипт будет проверять статус сохранённого взаимодействия. `--thinking medium` позволяет задать глубину рассуждения для модели, которая поддерживает эту настройку. [Потоковый ответ](https://aistudio.google.com/api-reference/generate-content/stream-generate-content) · [Фоновое выполнение](https://aistudio.google.com/docs/background-execution) · [Настройка рассуждения](https://aistudio.google.com/docs/thinking)

Для короткой вычитки конкретного текста можно задать `--brief-only --brief путь-к-правкам.txt --draft путь-к-черновику.md`. В таком проходе модель получает правки и сам черновик.

## Поиск отдельного ассета

Возьми у понравившегося сценария точную монтажную реплику и выданный запрос. Проверь картинку или звук по источнику. Если видишь смешной кадр сам, можешь дать автору сразу ссылку и точный момент вставки. Для поиска по описанию есть две команды:

```sh
python3 reels-scenarios/meme_search.py 'держи хлеб'
python3 reels-scenarios/meme_search.py --provider brave 'эминем кидает хлеб мем'
```

Первая команда ищет по отобранным локальным мемам. Вторая использует отдельный `BRAVE_SEARCH_API_KEY`. Для «держи хлеб» найден общий шаблон броска Эминема. Точную версию из ролика ещё нужно найти. [Шаблон](https://knowyourmeme.com/sensitive/photos/2481279-eminem) · [Как заносить найденные мемы в проект](../meme-sources.md)
