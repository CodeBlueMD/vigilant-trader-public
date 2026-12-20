# AI setup

Read when AI text is missing or wrong, or a login or model fails.

- Claude runs through `~/.local/bin/claude`, with tools off, no API key in its environment and a 30-second limit. Headlines are treated as untrusted data.
- AI writes the weekly summary, and filters and summarizes headlines. It can only pick from headlines already found.
- Passed an unattended launchd test on 2026-10-31: about 6 seconds per job.
- Claude only, no backup model. If Claude fails, the weekday email shows plain headlines with a red line naming the reason: login expired, plan usage limit hit, service busy, took longer than 30 seconds, model name not accepted, Claude Code not installed, or "didn't answer" for anything else. The log line has the kind and the full error.
- Busy or overloaded errors are retried up to 4 tries with growing waits. Nothing else is retried.
- If the login expires, AI text stops and the email says "Claude login expired". To fix it, run `~/.local/bin/claude auth login` in Terminal. Before 2026-12-02 this was wrongly labelled "usage limit hit" because the login error says "time limit" (seen 2026-11-30 to 2026-12-02).
- Groq, Gemini and local Gemma (Ollama) were all removed on 2026-11-29 at the owner's request. A 2026-11-29 test found Gemma repeated a fake headline's numbers as fact and refused the scoring task, so the owner judged it not accurate enough.
- Company results summaries read SEC filings. The SEC asks for a contact address in each request, so `SEC_CONTACT_EMAIL` is read from `.env` (don't print it) and sent only to sec.gov. If it's blank, that job is skipped with a log warning. Claude gets only the filing text, never portfolio figures; a summary with an advice word, a link, or a number not in the filing is thrown away. The number check only catches invented numbers: it can't tell if a real number is given the wrong meaning or units.
