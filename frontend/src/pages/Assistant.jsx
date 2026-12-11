import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  Bot,
  Eraser,
  Lightbulb,
  RefreshCw,
  Send,
  Sparkles,
  UserRound,
} from 'lucide-react';
import { Link } from 'react-router-dom';
import { api } from '../api';
import { useAuth } from '../context/AuthContext';
import { CardSkeleton, PageHeader } from '../components/ui/misc';

const PRIORITY_STYLE = {
  high: 'bg-red-50 text-red-700 ring-red-200',
  medium: 'bg-amber-50 text-amber-700 ring-amber-200',
  low: 'bg-emerald-50 text-emerald-700 ring-emerald-200',
};

export default function Assistant() {
  const { role, roleKey, user } = useAuth();
  const [messages, setMessages] = useState([]);
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [chatError, setChatError] = useState('');
  const [lastFailedQuestion, setLastFailedQuestion] = useState('');

  const [recommendations, setRecommendations] = useState([]);
  const [starterQuestions, setStarterQuestions] = useState([]);
  const [recLoading, setRecLoading] = useState(true);
  const [recError, setRecError] = useState('');
  const [recMeta, setRecMeta] = useState(null);

  const endRef = useRef(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages, busy, chatError]);

  const loadRecommendations = useCallback(async () => {
    setRecLoading(true);
    setRecError('');
    try {
      const data = await api('/assistant/recommendations');
      setRecommendations(data.recommendations || []);
      setStarterQuestions(data.starterQuestions || []);
      setRecMeta({ model: data.model, asOf: data.asOf, scope: data.scope });
    } catch (error) {
      setRecError(error.message || 'Unable to load Gemini business recommendations.');
      setRecommendations([]);
      setStarterQuestions([]);
    } finally {
      setRecLoading(false);
    }
  }, []);

  useEffect(() => {
    setMessages([]);
    setQuestion('');
    setChatError('');
    setLastFailedQuestion('');
    loadRecommendations();
  }, [user?.id, roleKey, loadRecommendations]);

  const ask = async (text = question, { appendUser = true } = {}) => {
    const q = text.trim();
    if (!q || busy) return;

    setChatError('');
    setLastFailedQuestion('');
    const historyPayload = messages
      .filter((m) => !m.isError)
      .slice(-10)
      .map((m) => ({ role: m.role, text: m.text }));

    if (appendUser) {
      setMessages((current) => [...current, { role: 'user', text: q }]);
      setQuestion('');
    }

    setBusy(true);
    try {
      const result = await api('/assistant/ask', {
        method: 'POST',
        body: JSON.stringify({ question: q, history: historyPayload }),
      });
      setMessages((current) => [
        ...current,
        {
          role: 'assistant',
          text: result.answer,
          suggestedQuestions: result.suggestedQuestions || [],
          source: `Gemini AI (${result.model || 'configured model'}) · Live SQLite data · ${result.scope || role.label}${
            result.asOf ? ` · as of ${new Date(result.asOf).toLocaleString('en-IN')}` : ''
          }`,
        },
      ]);
    } catch (error) {
      const message = error.message || 'Could not reach the Gemini assistant service.';
      setChatError(message);
      setLastFailedQuestion(q);
    } finally {
      setBusy(false);
    }
  };

  const clearConversation = () => {
    setMessages([]);
    setQuestion('');
    setChatError('');
    setLastFailedQuestion('');
  };

  const latestAssistantIdx = (() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i].role === 'assistant') return i;
    }
    return -1;
  })();

  return (
    <>
      <PageHeader
        title="AI Business Assistant"
        subtitle={`Powered by Google Gemini · live SQLite operations scoped to ${role.label.toLowerCase()}`}
        actions={
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className="btn-ghost"
              onClick={loadRecommendations}
              disabled={recLoading}
            >
              <RefreshCw size={15} className={recLoading ? 'animate-spin' : ''} /> Refresh insights
            </button>
            <button
              type="button"
              className="btn-ghost"
              onClick={clearConversation}
              disabled={!messages.length && !question && !chatError}
            >
              <Eraser size={15} /> Clear conversation
            </button>
          </div>
        }
      />

      <div className="mx-auto max-w-5xl space-y-5">
        <div className="flex min-h-[58vh] flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
          <div className="flex items-center justify-between gap-3 border-b border-slate-100 px-4 py-4 sm:px-6">
            <div className="flex items-center gap-3">
              <div className="rounded-xl bg-brand-50 p-2 text-brand-700">
                <Sparkles size={20} />
              </div>
              <div>
                <h2 className="font-semibold">FoodOps Assistant</h2>
                <p className="text-xs text-slate-500">
                  Contextual answers grounded in your authorized sales, orders, inventory, expenses, payments &amp; attendance
                </p>
              </div>
            </div>
            <span className="hidden items-center gap-1.5 rounded-full bg-brand-50 px-3 py-1 text-[11px] font-medium text-brand-800 sm:inline-flex">
              <Bot size={13} /> {recMeta?.model ? `Gemini · ${recMeta.model}` : 'Google Gemini AI'}
            </span>
          </div>

          <div className="flex-1 space-y-4 overflow-y-auto bg-[#fafbf8] p-4 sm:p-6" aria-live="polite">
            {!messages.length ? (
              <div className="mx-auto max-w-3xl py-4">
                <div className="mb-5 text-center">
                  <div className="mx-auto mb-3 flex h-12 w-12 items-center justify-center rounded-2xl bg-brand-50 text-brand-700">
                    <Bot size={24} />
                  </div>
                  <h3 className="text-lg font-semibold text-slate-900">Ask FoodOps AI anything about your outlets</h3>
                  <p className="mt-1 text-sm text-slate-500">
                    Select a suggested prompt below or ask a follow-up question in natural language.
                  </p>
                </div>

                {recLoading ? (
                  <div className="grid gap-2 sm:grid-cols-2">
                    {[1, 2, 3, 4].map((i) => <CardSkeleton key={i} className="h-12" />)}
                  </div>
                ) : starterQuestions.length > 0 ? (
                  <div className="grid gap-2 sm:grid-cols-2">
                    {starterQuestions.map((suggestion) => (
                      <button
                        key={suggestion}
                        type="button"
                        disabled={busy}
                        onClick={() => ask(suggestion)}
                        className="rounded-xl border border-slate-200 bg-white px-4 py-3 text-left text-sm text-slate-700 transition hover:border-brand-300 hover:bg-brand-50/40 disabled:opacity-60"
                      >
                        <span className="flex items-start gap-2">
                          <Sparkles size={15} className="mt-0.5 shrink-0 text-brand-700" />
                          {suggestion}
                        </span>
                      </button>
                    ))}
                  </div>
                ) : (
                  <p className="text-center text-xs text-slate-500">
                    Type a question below to start analyzing your permitted branch records.
                  </p>
                )}
              </div>
            ) : (
              messages.map((message, index) => (
                <div key={`${message.role}-${index}`} className="space-y-2">
                  <div className={`flex gap-3 ${message.role === 'user' ? 'justify-end' : ''}`}>
                    <div className={`flex max-w-[88%] gap-3 ${message.role === 'user' ? 'flex-row-reverse' : ''}`}>
                      <div
                        className={`mt-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-full ${
                          message.role === 'user' ? 'bg-slate-200 text-slate-700' : 'bg-brand-100 text-brand-700'
                        }`}
                      >
                        {message.role === 'user' ? <UserRound size={16} /> : <Bot size={17} />}
                      </div>
                      <div
                        className={`min-w-0 rounded-2xl px-4 py-3 text-sm leading-relaxed ${
                          message.role === 'user'
                            ? 'bg-brand-700 text-white'
                            : 'border border-slate-200 bg-white text-slate-800'
                        }`}
                      >
                        <p className="whitespace-pre-line">{message.text}</p>
                        {message.source && (
                          <p
                            className={`mt-2 border-t pt-2 text-[10px] ${
                              message.role === 'user' ? 'border-white/20 text-white/70' : 'border-slate-100 text-slate-400'
                            }`}
                          >
                            {message.source}
                          </p>
                        )}
                      </div>
                    </div>
                  </div>

                  {index === latestAssistantIdx && message.suggestedQuestions?.length > 0 && !busy && (
                    <div className="flex flex-wrap gap-2 pl-11">
                      {message.suggestedQuestions.map((followUp) => (
                        <button
                          key={followUp}
                          type="button"
                          onClick={() => ask(followUp)}
                          className="inline-flex items-center gap-1.5 rounded-full border border-brand-200 bg-white px-3 py-1.5 text-xs font-medium text-brand-800 transition hover:border-brand-400 hover:bg-brand-50"
                        >
                          <Sparkles size={12} className="text-brand-600" />
                          {followUp}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              ))
            )}

            {busy && (
              <div className="flex items-center gap-2.5 pl-11 text-xs font-medium text-slate-500">
                <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-brand-200 border-t-brand-700" />
                Analyzing live branch data with Gemini AI…
              </div>
            )}

            {chatError && (
              <div role="alert" className="ml-11 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800">
                <span className="flex items-center gap-2">
                  <AlertCircle size={15} className="shrink-0 text-red-600" />
                  {chatError}
                </span>
                {lastFailedQuestion && (
                  <button
                    type="button"
                    className="rounded-lg border border-red-200 bg-white px-2.5 py-1 font-semibold text-red-700 hover:bg-red-100"
                    onClick={() => ask(lastFailedQuestion, { appendUser: false })}
                  >
                    Retry
                  </button>
                )}
              </div>
            )}

            <div ref={endRef} />
          </div>

          <form
            className="flex gap-2 border-t border-slate-100 bg-white p-3 sm:p-4"
            onSubmit={(event) => {
              event.preventDefault();
              ask();
            }}
          >
            <input
              className="input flex-1"
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder="Ask about sales, orders, inventory, expenses, attendance, or payments…"
              maxLength={500}
              disabled={busy}
              aria-label="Ask the FoodOps Assistant"
            />
            <button
              type="submit"
              className="btn-primary"
              disabled={busy || !question.trim()}
              aria-label="Send question"
            >
              <Send size={16} />
              <span className="hidden sm:inline">{busy ? 'Thinking…' : 'Send'}</span>
            </button>
          </form>
        </div>

        <section className="card p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2.5">
              <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand-50 text-brand-700">
                <Lightbulb size={18} />
              </span>
              <div>
                <h3 className="font-semibold text-slate-900">AI Business Recommendations</h3>
                <p className="text-xs text-slate-500">
                  Generated by Gemini from your authorized live SQLite records
                </p>
              </div>
            </div>
            {recMeta?.asOf && (
              <span className="text-[11px] text-slate-400">
                Updated {new Date(recMeta.asOf).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })}
              </span>
            )}
          </div>

          {recLoading ? (
            <div className="grid gap-3 md:grid-cols-2">
              {[1, 2].map((i) => <CardSkeleton key={i} className="h-28" />)}
            </div>
          ) : recError ? (
            <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800">
              <span className="flex items-center gap-2">
                <AlertCircle size={15} className="shrink-0 text-red-600" />
                {recError}
              </span>
              <button
                type="button"
                className="rounded-lg border border-red-200 bg-white px-2.5 py-1 font-semibold text-red-700 hover:bg-red-100"
                onClick={loadRecommendations}
              >
                Retry
              </button>
            </div>
          ) : recommendations.length > 0 ? (
            <div className="grid gap-3 md:grid-cols-2">
              {recommendations.map((rec, idx) => (
                <article key={`${rec.title}-${idx}`} className="flex flex-col justify-between rounded-xl border border-slate-200 bg-slate-50/50 p-4">
                  <div>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[11px] font-semibold uppercase tracking-wider text-brand-700">{rec.category}</span>
                      <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold capitalize ring-1 ring-inset ${PRIORITY_STYLE[rec.priority] || PRIORITY_STYLE.medium}`}>
                        {rec.priority} priority
                      </span>
                    </div>
                    <h4 className="mt-1.5 text-sm font-semibold text-slate-900">{rec.title}</h4>
                    <p className="mt-1 text-xs leading-5 text-slate-600">{rec.insight}</p>
                    <p className="mt-2 text-xs font-medium text-brand-800">Recommended action: {rec.action}</p>
                  </div>
                  {rec.followUpPrompt && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => ask(rec.followUpPrompt)}
                      className="mt-3 inline-flex w-fit items-center gap-1 text-xs font-semibold text-brand-700 hover:text-brand-900 disabled:opacity-50"
                    >
                      Ask AI for details <ArrowRight size={13} />
                    </button>
                  )}
                </article>
              ))}
            </div>
          ) : (
            <p className="text-sm text-slate-500">No recommendations returned for the current scope.</p>
          )}
        </section>

        <p className="text-xs text-slate-400">
          Responses are generated by Google Gemini using authorized SQLite records for your role and permitted outlets.{' '}
          <Link className="font-medium text-brand-700 hover:underline" to="/analytics">Open analytics</Link> ·{' '}
          <Link className="font-medium text-brand-700 hover:underline" to="/monitoring">Review monitoring</Link>
        </p>
      </div>
    </>
  );
}
