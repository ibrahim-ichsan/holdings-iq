"""The two Gemini features on the Thesis & Stock pages (CONTRACT section 13).

1. "Suggest rules from text" in the thesis form:
   - Deterministic ambiguity preflight (ambiguous_growth_sentences) runs BEFORE Gemini
     invocation or quota reservation, with a 1-click interactive clarification UI.
   - Gemini proposes rules from clear text, Python validates every rule, and the kept ones
     are added to the rules table (not saved until the user clicks Save thesis).
2. "Explain with AI" on the Rule check tab:
   - Supports breached theses (Needs review) AND passing theses (Pass / Pass with missing data).
   - Wrapped in an isolated @st.fragment in public_demo mode so clicking Explain with AI
     never dims or reloads the sidebar, while keeping inline quota counts live and accurate.
"""
import streamlit as st

from config.demo_mode import daily_ai_limit, is_public_demo, session_ai_limit
from src.analysis.event_calcs import today_utc
from src.analysis.rule_checker import (
    RESULT_NOT_MONITORED, RESULT_PARTIAL, RESULT_PASS, RESULT_REVIEW, RESULT_UNAVAILABLE,
    overall_result)
from src.analysis.rule_history import history_lines, history_table
from src.llm.client import (
    BUSY, CONSENT_REQUIRED, DAILY_QUOTA, SESSION_QUOTA, UNAVAILABLE,
    forget_failure, gemini_key_present, last_failure)
from src.llm.explain_breach import (
    event_lines, explain_breach, explain_thesis, news_lines)
from src.llm.thesis_to_rules import (
    ambiguous_growth_sentences, clarify_ambiguous_growth, thesis_to_rules)
from src.ui import events_panel
from src.ui.news_tab import company_news_for, industry_news_for
from src.validation.thesis_rules import format_rule

SUGGEST_KEY = "ai_suggestion"        # {form suffix: {"rules": [...], "version": n}}
MESSAGE_KEY = "ai_suggestion_message"
CLARIFY_KEY = "ai_clarify_pending"   # {form suffix: {"sentences": [...], "text": str}}
EXPLAIN_KEY = "ai_explanations"      # {(ticker, version, ...): dict or None}
SCROLL_SEQ_KEY = "_hiq_suggest_scroll_seq"
SCROLL_DONE_KEY = "_hiq_suggest_scrolled_seq"
SCROLL_TARGET_KEY = "_hiq_suggest_scroll_target"  # "rules" | "feedback"
AI_ICON = ":material/auto_awesome:"

NO_KEY = ("AI suggestions need a Gemini API key. Add GEMINI_API_KEY to the .env file. "
          "You can still add rules by hand.")
NO_TEXT = "Write your thesis first, then AI can suggest rules from it."
FAILED = ("Couldn't reach AI right now. Your text is safe. Try again in a minute, or "
          "add rules by hand.")
BUSY_MESSAGE = "Gemini is busy right now. Try again in a minute."
DEMO_UNAVAILABLE = (
    "AI assistance is currently unavailable. "
    "Rule checks and manual rule editing remain available."
)
DEMO_PAUSED = (
    "AI assistance is temporarily paused. "
    "Market data, rule checks, and manual rule editing remain available."
)
DEMO_CONSENT_NEEDED = (
    "Enable AI features in the sidebar to use AI suggestions or explanations, "
    "or edit rules manually below."
)
NOTHING = ("No numbers for the six supported metrics were found in your text, so nothing was "
           "added. Write numbers as digits, like \"revenue growth above 5%\".")


def _demo_failure_message(reason):
    """Concise, honest status message for public-edition AI failures and quota limits."""
    if reason == CONSENT_REQUIRED:
        return "info", DEMO_CONSENT_NEEDED
    if reason == SESSION_QUOTA:
        return "warning", (
            f"Session AI limit reached ({session_ai_limit()}/{session_ai_limit()} requests used). "
            "Rule checks and manual editing remain available."
        )
    if reason == DAILY_QUOTA:
        return "warning", (
            f"Daily AI limit reached ({daily_ai_limit()}/{daily_ai_limit()} requests today). "
            "Rule checks and manual editing remain available."
        )
    if reason == UNAVAILABLE:
        from config.demo_mode import is_ai_disabled
        return "warning", DEMO_PAUSED if is_ai_disabled() else DEMO_UNAVAILABLE
    if reason == BUSY:
        return "warning", BUSY_MESSAGE
    return "error", FAILED


# --- suggest rules ------------------------------------------------------------------

def merge_rules(existing, proposed):
    """(rules for the table, rules added, number already in the table). Existing rows
    keep their order; new ones go at the end; exact duplicates are not added."""
    have = {(r["metric"], r["operator"], r["value"]) for r in existing}
    added = [r for r in proposed if (r["metric"], r["operator"], r["value"]) not in have]
    return existing + added, added, len(proposed) - len(added)


def dropped_message(item):
    """(kind, text) for one rule that was not added."""
    rule, detail = item["rule"], item.get("detail")
    if item.get("kind") == "ambiguous" and detail:
        return ("warning", f'{rule} wasn\'t added because "{detail}" is ambiguous: '
                           "specify whether you mean Revenue growth or EPS growth, then try "
                           "again or add the rule to the table yourself.")
    if item.get("kind") == "words":
        digit = rule.split()[-1].rstrip("%x")
        return ("warning", f'{rule} wasn\'t added because "{detail}" is written as a word. '
                           f"Write it as a digit ({digit}) and press Suggest rules from text "
                           "again, or add the rule to the table yourself.")
    if item.get("kind") == "not_written":
        return ("caption", f"{rule} wasn't added: {rule.split()[-1]} isn't in your text.")
    if item.get("kind") == "unsupported" and detail:
        return ("caption", f"{detail[0].upper()}{detail[1:]} can't be checked yet, so it "
                           "wasn't added.")
    return ("caption", f"Not added: {rule} ({item['reason']}).")


def suggestion_messages(result, existing_count):
    """(kind, text) messages for the result of thesis_to_rules after merging."""
    merged, added, duplicates = merge_rules(result["existing"], result["rules"])
    messages = []
    if added:
        first, last = existing_count + 1, existing_count + len(added)
        rows = f"row {first}" if first == last else f"rows {first} to {last}"
        rule_word = "rule" if len(added) == 1 else "rules"
        messages.append(("success", f"Added {len(added)} {rule_word} from your text, {rows}: "
                         + "; ".join(format_rule(r) for r in added)
                         + f". Check {'it' if len(added) == 1 else 'them'}, then press Save "
                           "thesis."))
    for note in result.get("notes") or []:
        messages.append(("info", note + " Change it in the table if you meant something "
                                        "else."))
    dropped = [dropped_message(item) for item in result["dropped"]]
    messages += [m for m in dropped if m[0] == "warning"]
    already_flagged = {item.get("detail") for item in result["dropped"]
                       if item.get("kind") == "ambiguous"}
    for sentence in result.get("clarifications") or []:
        if sentence not in already_flagged:
            messages.append((
                "warning",
                f'Clarification needed for "{sentence}": specify whether you mean '
                "Revenue growth or EPS growth, then try again or add the rule to the "
                "table yourself.",
            ))
    if duplicates:
        messages.append(("caption", f"{duplicates} suggested rule"
                         f"{' was' if duplicates == 1 else 's were'} already in the table."))
    messages += [m for m in dropped if m[0] != "warning"]
    if result["ignored"]:
        quotes = "; ".join(f'"{i}"' for i in result["ignored"])
        they = "it has" if len(result["ignored"]) == 1 else "they have"
        messages.append(("caption", f"Kept in your text but not checked, because {they} no "
                                    f"number for one of the six metrics: {quotes}"))
    if not added and not duplicates and not result.get("clarifications"):
        messages.insert(0, ("info", NOTHING))
    return merged, messages


def preflight_ambiguity(text):
    """Deterministic preflight check BEFORE Gemini invocation or quota reservation.

    Returns list of ambiguous bare-growth sentences, or [] when text is clear to send.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    return ambiguous_growth_sentences(text)


def suggest(suffix, text, ticker, existing):
    """Preflight ambiguity locally (0 API calls, 0 quota), then ask Gemini for rules."""
    demo = is_public_demo()
    clarify_store = st.session_state.setdefault(CLARIFY_KEY, {})
    clarify_store.pop(suffix, None)

    if not (text or "").strip():
        messages, merged = [("info", NO_TEXT)], None
    elif preflight_ambiguity(text):
        # UAT-07 P1 fix: catch bare numeric 'growth' BEFORE invoking Gemini or consuming quota!
        ambiguous = preflight_ambiguity(text)
        clarify_store[suffix] = {"sentences": ambiguous, "text": text}
        quoted = "; ".join(f'"{s}"' for s in ambiguous)
        messages = [(
            "warning",
            f"Clarification needed before running AI (no AI quota used): {quoted} — "
            "specify whether you mean Revenue growth or EPS growth using the options below, "
            "or edit your text directly.",
        )]
        merged = None
    elif demo:
        from src.demo.consent import has_ai_consent
        if not has_ai_consent():
            messages, merged = [("info", DEMO_CONSENT_NEEDED)], None
        elif not gemini_key_present():
            messages, merged = [("warning", DEMO_UNAVAILABLE)], None
        else:
            with st.spinner("Analyzing thesis and suggesting rules..."):
                forget_failure()
                result = thesis_to_rules(text, ticker or "a sample company")
            if result is None:
                kind, msg = _demo_failure_message(last_failure())
                messages, merged = [(kind, msg)], None
            else:
                merged, messages = suggestion_messages({**result, "existing": existing},
                                                       len(existing))
    elif not gemini_key_present():
        messages, merged = [("warning", NO_KEY)], None
    else:
        with st.spinner("Analyzing thesis and suggesting rules..."):
            forget_failure()
            result = thesis_to_rules(text, ticker or "a US-listed stock")
        if result is None:
            busy = last_failure() == BUSY
            msg_text = f"{BUSY_MESSAGE} Your text is safe." if busy else FAILED
            messages, merged = [("warning" if busy else "error", msg_text)], None
        else:
            merged, messages = suggestion_messages({**result, "existing": existing},
                                                   len(existing))
    store = st.session_state.setdefault(SUGGEST_KEY, {})
    if merged is not None:
        version = store.get(suffix, {}).get("version", 0) + 1
        store[suffix] = {"rules": merged, "version": version}
    st.session_state[MESSAGE_KEY] = {"suffix": suffix, "messages": messages}
    # Explicitly initiated Suggest rules action: schedule a one-shot scroll when the target
    # (generated rules or clarification/validation panel) sits below the mobile viewport.
    target = "rules" if (merged is not None and any(k == "success" for k, _ in messages)) else "feedback"
    st.session_state[SCROLL_TARGET_KEY] = target
    st.session_state[SCROLL_SEQ_KEY] = int(st.session_state.get(SCROLL_SEQ_KEY, 0)) + 1
    if demo:
        from src.demo.demo_ui import sync_sidebar_quota
        sync_sidebar_quota()


def render_suggest_scroll_if_needed():
    """One-shot static JS scroll strictly after an explicit Suggest rules action when the
    result anchor lies below the visible viewport. Zero user input is ever interpolated."""
    seq = int(st.session_state.get(SCROLL_SEQ_KEY, 0))
    done = int(st.session_state.get(SCROLL_DONE_KEY, 0))
    if seq <= done:
        return
    st.session_state[SCROLL_DONE_KEY] = seq
    target_key = st.session_state.get(SCROLL_TARGET_KEY)
    anchor_id = "hiq-suggest-rules-anchor" if target_key == "rules" else "hiq-suggest-feedback-anchor"
    st.html(
        f"""
        <script data-hiq-scroll="{seq}">
        (function() {{
            try {{
                var scrollIfOffscreen = function() {{
                    var el = document.getElementById('{anchor_id}')
                        || document.getElementById('hiq-suggest-feedback-anchor');
                    if (!el) return;
                    var rect = el.getBoundingClientRect();
                    if (rect.top > window.innerHeight * 0.55 || rect.bottom > window.innerHeight || rect.top < 0) {{
                        var scroller = document.querySelector('section[data-testid="stMain"]')
                            || document.querySelector('[data-testid="stAppViewContainer"]')
                            || document.scrollingElement
                            || document.documentElement;
                        if (scroller && typeof scroller.scrollTo === 'function') {{
                            var targetTop = Math.max(0, scroller.scrollTop + rect.top - 90);
                            scroller.scrollTo({{ top: targetTop, behavior: 'smooth' }});
                        }}
                        if (typeof el.scrollIntoView === 'function') {{
                            el.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
                        }}
                    }}
                }};
                requestAnimationFrame(scrollIfOffscreen);
                setTimeout(scrollIfOffscreen, 150);
                setTimeout(scrollIfOffscreen, 400);
            }} catch (e) {{}}
        }})();
        </script>
        """,
        unsafe_allow_javascript=True,
    )


def render_clarification(suffix, text_key):
    """Compact interactive 1-click clarification UI for ambiguous bare-growth input."""
    pending = st.session_state.get(CLARIFY_KEY, {}).get(suffix)
    if not pending:
        return False
    with st.container(border=True):
        st.markdown("**Which growth metric did you mean?** :gray[(no AI quota used)]")
        c1, c2, c3, c4 = st.columns([1.2, 1.0, 1.0, 0.8])

        def _apply(choice):
            updated = clarify_ambiguous_growth(pending["text"], choice)
            st.session_state[text_key] = updated
            st.session_state.get(CLARIFY_KEY, {}).pop(suffix, None)
            st.session_state[MESSAGE_KEY] = {
                "suffix": suffix,
                "messages": [("info", "Updated your thesis wording. Press **Suggest rules from text** to continue.")],
            }

        def _dismiss():
            st.session_state.get(CLARIFY_KEY, {}).pop(suffix, None)

        c1.button("Revenue growth", key=f"clarify_rev_{suffix}", width="stretch",
                  on_click=_apply, args=("revenue",))
        c2.button("EPS growth", key=f"clarify_eps_{suffix}", width="stretch",
                  on_click=_apply, args=("eps",))
        c3.button("Both", key=f"clarify_both_{suffix}", width="stretch",
                  on_click=_apply, args=("both",))
        c4.button("Dismiss", key=f"clarify_dismiss_{suffix}", width="stretch",
                  on_click=_dismiss)
    return True


def editor_seed(suffix, saved_rules):
    """(rules to show in the editor, editor key version)."""
    seed = st.session_state.get(SUGGEST_KEY, {}).get(suffix)
    return (seed["rules"], seed["version"]) if seed else (saved_rules, 0)


def forget(suffix):
    """After a save, clear pending suggestions and clarifications for this form."""
    st.session_state.get(SUGGEST_KEY, {}).pop(suffix, None)
    st.session_state.get(CLARIFY_KEY, {}).pop(suffix, None)


def render_messages(suffix):
    shown = st.session_state.get(MESSAGE_KEY)
    if not shown or shown["suffix"] != suffix:
        return
    st.session_state.pop(MESSAGE_KEY)
    for kind, text in shown["messages"]:
        getattr(st, kind)(text)


# --- explain a thesis (breached OR passing) -----------------------------------------

BREACH_SECTIONS = (("what_changed", "What changed"),
                   ("why_it_matters", "Why it matters for your thesis"),
                   ("look_next", "What to look at next"))
PASS_SECTIONS = (("what_holds", "What holds"),
                 ("why_it_matters", "Why it matters for your thesis"),
                 ("look_next", "What to look at next"))
SECTIONS = BREACH_SECTIONS
NEWS_NOTE = ("Recent company and industry headlines are part of the facts when they are "
             "available. A sentiment word is a reading of a headline, not a fact about the "
             "company.")
NOT_SHOWN = ("The explanation referenced numbers outside your verified figures, so it was "
             "not shown. Press Explain with AI to try again.")
NOT_REACHED = "Couldn't reach AI right now. Try again in a minute."


def explain_facts(record, result, today):
    """(past years lines, events lines, news lines) for AI explanation, worked out in Python."""
    table, data = result
    history = history_lines(history_table(table, data))
    ticker = record["ticker"]
    events = event_lines(events_panel.events_for("actions", ticker),
                         events_panel.events_for("filings", ticker), today)
    news = news_lines(company_news_for(ticker), industry_news_for(ticker))
    return history, events, news


def _plain(text):
    """Gemini's sentence as plain text in st.markdown ("$" would start a formula)."""
    return text.replace("$", "\\$")


def _explain_cache_key(record, table, data):
    """Exact snapshot key so any edit to thesis, rules, period, or figures invalidates cache."""
    rules_sig = tuple(
        (r.get("metric"), r.get("operator"), r.get("target"), r.get("actual"), r.get("status"))
        for r in (table or [])
    )
    return (
        record["ticker"],
        record["version"],
        record.get("text"),
        (data or {}).get("fiscal_year_end"),
        (data or {}).get("as_of"),
        rules_sig,
    )


def explanation_eligible(label):
    """True when a thesis has evaluated rules eligible for on-demand AI explanation."""
    return label in (RESULT_REVIEW, RESULT_PASS, RESULT_PARTIAL)


def _render_explain_body(record, result):
    table, data = result
    label = overall_result(table)
    demo = is_public_demo()

    if not explanation_eligible(label):
        if demo:
            if label == RESULT_NOT_MONITORED:
                st.caption("Add at least one measurable rule on the Thesis tab to enable AI explanations.")
            elif label == RESULT_UNAVAILABLE:
                st.caption("AI explanation is unavailable until financial figures can be evaluated.")
        return

    is_breach = label == RESULT_REVIEW
    cache = st.session_state.setdefault(EXPLAIN_KEY, {})
    key = _explain_cache_key(record, table, data)

    if key not in cache:
        inline_quota_slot = st.empty()
        if demo:
            from config.demo_mode import is_ai_disabled
            from src.demo.consent import ensure_session_identity, has_ai_consent
            from src.demo.telemetry_store import get_quota_status
            if not has_ai_consent():
                st.info(DEMO_CONSENT_NEEDED)
                return
            if is_ai_disabled():
                st.warning(DEMO_PAUSED)
                return
            _, session_id = ensure_session_identity()
            quota = get_quota_status(session_id)
            if not gemini_key_present():
                st.warning(DEMO_UNAVAILABLE)
                return
            if not quota.allowed:
                reason_code = (
                    SESSION_QUOTA if quota.reason == "session_limit"
                    else DAILY_QUOTA if quota.reason == "daily_limit"
                    else UNAVAILABLE
                )
                kind, msg = _demo_failure_message(reason_code)
                getattr(st, kind)(msg)
                return
            inline_quota_slot.caption(
                f"AI quota: {quota.session_remaining} of {quota.session_limit} remaining this session."
            )
        btn_help = (
            "Explains why the broken rules matter for your thesis, using your figures, "
            "past years, events, filings, and recent headlines."
            if is_breach else
            "Explains how the current passing figures support your thesis and what to monitor next."
        )
        if not st.button("Explain with AI", icon=AI_ICON,
                         key=f"explain_ai_btn_{record['ticker']}_{record['version']}",
                         help=btn_help):
            return
        if not gemini_key_present():
            from config.demo_mode import is_ai_disabled
            st.warning((DEMO_PAUSED if is_ai_disabled() else DEMO_UNAVAILABLE) if demo else
                       "Explanations need a Gemini API key. Add GEMINI_API_KEY to the .env "
                       "file.")
            return
        with st.spinner("Generating AI explanation..."):
            today = today_utc()
            history, events, news = explain_facts(record, result, today)
            forget_failure()
            if is_breach:
                cache[key] = explain_breach(record, table, (data or {}).get("fiscal_year_end"),
                                            history, events, news)
            else:
                cache[key] = explain_thesis(record, table, (data or {}).get("fiscal_year_end"),
                                            history, events, news)
        if demo:
            from src.demo.demo_ui import sync_sidebar_quota
            sync_sidebar_quota()
            inline_quota_slot.empty()
    parts = cache[key]
    if parts is None:
        reason = last_failure()
        if demo and reason in (CONSENT_REQUIRED, SESSION_QUOTA, DAILY_QUOTA, UNAVAILABLE, BUSY):
            kind, msg = _demo_failure_message(reason)
            getattr(st, kind)(msg)
        else:
            st.warning(BUSY_MESSAGE if reason == BUSY else NOT_REACHED if reason else NOT_SHOWN)
        cache.pop(key, None)
        return

    sections = BREACH_SECTIONS if "what_changed" in parts else PASS_SECTIONS
    if is_breach:
        title_text = f"Why {record['ticker']} needs review"
    elif label == RESULT_PARTIAL:
        title_text = f"Why {record['ticker']} passes (with missing data)"
    else:
        title_text = f"Why {record['ticker']} currently passes"

    with st.container(border=True):
        heading = (f"**{title_text}** :blue-badge[AI explanation]"
                   if demo else f"**{title_text}**")
        st.markdown(heading)
        for name, title in sections:
            st.markdown(f"**{title}**  \n{_plain(parts[name])}")
        if demo:
            from src.demo.consent import ensure_session_identity
            from src.demo.telemetry_store import get_quota_status
            _, session_id = ensure_session_identity()
            q = get_quota_status(session_id)
            st.caption(
                f"Grounded in your saved thesis and verified figures · "
                f"AI quota: {q.session_remaining}/{q.session_limit} left this session."
            )
        else:
            st.caption(NEWS_NOTE)


def render_explain(record, result):
    """Render on-demand AI explanation (runs inside the isolated Stock fragment in public_demo)."""
    _render_explain_body(record, result)
