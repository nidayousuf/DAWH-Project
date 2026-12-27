# "Ask me" chat assistant (Power BI custom visual)

Support chatbot inside the SDI (Phase 1), TRC (Phase 3) and ENT (Phase 4) Power BI dashboards.
* Every page: a red **Ask me** bubble at the bottom of the Filters pane opens the chat there (x closes it).
* Page tab **Ask me**: the same chat on a full page.

How it answers (hybrid):
1. **Built-in (offline):** `src/engine.ts` answers sales questions from the rows bound to the visual (follows the page slicers)
   and explains every dashboard term. No internet needed.
2. **Warehouse API:** questions it is not sure about go to `POST http://localhost:8010/assistant/ask`
   (`ingestion/assistant.py` rules over all SDI data).
3. **AI model (optional):** if `assistant_ai.env` is set up, the API asks an AI model (online Gemini, or offline Ollama)
   to write one read-only SQL query, runs it safely (SELECT only, allowed tables, read-only transaction, 8 s timeout)
   and phrases the answer (`ingestion/assistant_ai.py`).
If the API is not running, the visual stays in offline mode.

Build: `npm install` then `pbiviz package` (built copy: `powerbi/visuals/AskMe_Assistant.pbiviz`).
