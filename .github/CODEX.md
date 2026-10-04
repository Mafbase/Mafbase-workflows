# Codex в GitHub Actions

В `mafbase-backend`, `mafbase-app` и `seating-generator-info` используются общие actions:

- `codex-code-review`: ревью новых и обновлённых PR с замечаниями к добавленным строкам.
- `codex-interactive`: запросы `@codex` в issues, комментариях PR и ревью.
- `reusable-codex-doctor.yml`: диагностика завершённых запусков и issue с подтверждёнными проблемами.

## Раннер

Actions выполняются на `[self-hosted, macOS]`. Нужны `git`, `python3`, `gh`, Codex CLI и действующий `codex login`. CI использует подписку ChatGPT и постоянный auth cache пользователя раннера; OpenAI API key и Claude OAuth secret не нужны.

На Mac установлен Codex CLI **0.160.0** вместе с `codex-code-mode-host` той же версии. Исполняемые файлы доступны через `~/.local/bin`; actions добавляют этот каталог и `/opt/homebrew/bin` в PATH. Авторизация сохраняется в `~/.codex/auth.json`, каталог имеет права `700`, файл — `600`. Codex обновляет авторизацию на месте. Не включайте файл авторизации в Git, артефакты или логи.

Проверка:

```bash
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
codex --version
codex login status
```

Приватный `mafbase-proto` загружается существующим SSH-ключом раннера. URL `git@github-alt:` переписывается в `git@github.com:` только для команды обновления submodules. `GITHUB_TOKEN` caller-репозитория не предоставляет доступа к соседнему приватному репозиторию.

Flutter-workflows устанавливают FVM **4.3.1** и Flutter **3.41.3**. Команды Flutter и Dart выполняются через FVM.

## Права и публикация

Ревью выполняется только для открытых PR внутри того же репозитория. Запросы `@codex` должны поступать от OWNER/MEMBER/COLLABORATOR; общая action дополнительно проверяет право write через GitHub API. PR из fork не запускают Codex.

Codex работает в `read-only` sandbox для ревью/диагностики и `workspace-write` для правок. GitHub-токен удаляется из окружения процесса Codex. Промпт передаётся через stdin. Результаты публикует Python-скрипт после проверки ответа; для ревью также проверяются SHA и строки diff. Ошибка CLI или пустой ответ завершают job ошибкой.

Интерактивные правки сохраняются в существующую ветку PR или отдельную ветку `codex/issue-<number>-<run-id>`. Скрипт не пушит в default/base branch, не меняет ссылки submodules и исключает служебную память из staging. Для создания PR через `GITHUB_TOKEN` политика организации и репозитория должна разрешать **Allow GitHub Actions to create and approve pull requests**. При запрете скрипт сохраняет ветку и публикует ссылку для ручного создания PR. Скрипт публикует ревью с событием COMMENT и не одобряет и не сливает PR.

`codex-interactive` принимает `ci_workflow` (имя файла CI Tests). Caller-workflow должен предоставить `actions: write`, а CI Tests — поддерживать `workflow_dispatch`. После bot push скрипт явно запускает проверки для опубликованной ветки.

В action можно передать дополнительный `system_prompt` и необязательный `model`. Без `model` используется модель по умолчанию установленного Codex CLI; reasoning effort установлен в `high`.

## Публикация миграции

Сначала опубликуйте изменения в `main` репозитория `Mafbase-workflows`, затем workflows потребителей: они ссылаются на общие actions через `@main`. До публикации новые GitHub workflows не действуют.

## Проверки

```bash
python3 -m unittest discover -s .github/scripts -p 'test_*.py'
actionlint .github/workflows/reusable-codex-doctor.yml
```

После публикации проверьте новый PR и запрос `@codex` от пользователя с правом write. Пуши от стандартного `GITHUB_TOKEN` не создают обычные push/pull_request запуски. Поэтому CI Tests запускаются через `workflow_dispatch`; автоматическое повторное Codex Review появляется при следующем ручном push. Деплой выполняется только для main, поэтому dispatch проверок в ветке Codex не публикует приложение.

Документация OpenAI: [non-interactive Codex](https://learn.chatgpt.com/docs/non-interactive-mode), [авторизация на headless-устройствах](https://learn.chatgpt.com/docs/auth#login-on-headless-devices).
