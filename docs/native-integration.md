# Нативні сесії AgentForge

1. Запусти `Start-AgentForge.cmd --no-open` і залиш сервіс працювати.
2. Зареєструй міст потрібного клієнта з кореня AgentForge.

```powershell
.\scripts\install-native.ps1 -Client codex
.\scripts\install-native.ps1 -Client claude
```

Відкрий новий чат у потрібному Git-проєкті. Зареєстрований MCP називається `agentforge-native`. Файл скілу підказує клієнту прив’язати поточний Git-корінь і перевірити рекомендацію маршруту для відповідних задач. Виклик скілу залежить від клієнта. Якщо скіл не підхопився, виклич `agentforge-native` в інтерфейсі клієнта.

Дозвіл на безкоштовних воркерів потрібен у налаштуваннях сервісу й для конкретного проєкту. Встановлюй його лише для джерел, які можна передавати OpenRouter.

```powershell
python -m agentforge.cli project-consent D:\git\my-project allow
python -m agentforge.cli project-consent D:\git\my-project revoke
```

У **Direct** делегування відхиляється. **Auto** і **Swarm** враховують перевірену якість воркерів, тому відсутність історії може означати виконання напряму. Прив’язка та завершення наразі відбуваються через MCP. Модель і токени зовнішнього координатора, які клієнт не передає, недоступні.

Стан реєстрації показує `-Action status`, видалення реєстрації виконує `-Action disconnect`. Записи попередніх конфігурацій MCP мають власні назви. [Codex MCP](https://developers.openai.com/codex/mcp) [Claude Code MCP](https://code.claude.com/docs/en/mcp)

## Явна згода проєкту (breaking change)

Делегування зовнішнім моделям тепер вимагає **явної** згоди проєкту: `project-consent <repo> allow` записує `"openrouter_consent": true` у `<repo>/.agentforge/settings.json`. Відсутній файл або ключ означає відмову, колишнє «увімкнено за замовчуванням» прибрано. Одна політика (`agentforge/policy.py`) діє в нативному шлюзі, окремому MCP-сервері та `agentforge.cli enqueue`; планувальник перевіряє її перед кожною спробою, тож відкликання зупиняє нові виклики одразу. Git worktree не є пісочницею безпеки (AF-02 ще не зроблено).

## Відновлення воркерів

Невдалі спроби повторюються й перемикаються на інші безкоштовні моделі автоматично (типові значення в таблиці README, ключ `recovery` у `settings.json`). Статуси: `queued`, `starting`, `running`, `testing`, `retry_wait`, `completed`, `validation_failed`, `recovery_exhausted`, `failed`, `cancelled`, `blocked`.

- Не дублюй локально задачу в `queued/starting/running/testing/retry_wait`. Чекай через `agentforge_wait` (до 25 с за виклик).
- Бери задачу собі лише при `recovery_exhausted` з `fallback_allowed: true` (причина в `fallback_reason`), при Direct/відсутній згоді або фатальних `auth`/`config_fatal` (скажи користувачу, не повторюй).
- `agentforge_cancel_task` скасовує задачу; `agentforge_enqueue` приймає `idempotency_key`; `agentforge_result` має `offset`/`limit` і показує нові файли.
- Реєстр охолодження лише в пам’яті сервісу й губиться при перезапуску.

## Кілька чатів в одному проєкті

Чати одного проєкту ділять один планувальник і ліміт воркерів (`max_workers`); кожен чат має власний run. `agentforge_pause` ставить на паузу лише задачі вашого чату, `agentforge_stop` скасовує лише їх. Планувальник зупиняється, коли закривається останній чат проєкту й черга спорожніла. Залежна задача стартує лише після `agentforge_integrated` для попередньої. `agentforge_integrated` перевіряє робоче дерево: кожен файл із `acceptance` (changed/untracked) має збігатися з копією у worktree (CRLF/LF ігноруються), інакше помилка зі списком файлів. `agentforge_result` повертає `acceptance`.

Відомі проєкти зберігаються в `workspace/.agentforge/projects.json`. Під час старту сервіс лише позначає стан: перерваний run скасовує свої задачі, осиротілі `starting/running/testing` переходять у `retry_wait`, а без згоди на делегування — у `recovery_exhausted` (`fatal: permission`). Воркери при цьому не запускаються; відновлення робить звичайний `agentforge_start`.
