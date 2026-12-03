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
