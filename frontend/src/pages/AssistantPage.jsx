import { useState } from 'react'
import { BookOpenCheck, Bot, Search, ShieldQuestion } from 'lucide-react'
import PageHeader from '../components/PageHeader'
import { EmptyState, ErrorState, LoadingState, apiErrorMessage } from '../components/AsyncState'
import api from '../services/api'

export default function AssistantPage() {
  const [question, setQuestion] = useState('')
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  async function askQuestion(value = question) {
    const normalized = value.trim()
    if (!normalized || loading) return
    setLoading(true)
    setError('')
    try {
      const response = await api.post(
        '/assistant/ask',
        { question: normalized },
        { timeout: 180000 },
      )
      setResult(response.data)
    } catch (requestError) {
      const timedOut = ['ECONNABORTED', 'ETIMEDOUT'].includes(requestError?.code)
      setError(timedOut
        ? 'The assistant is taking longer than expected. Please try again in a moment.'
        : apiErrorMessage(requestError))
    } finally {
      setLoading(false)
    }
  }

  function handleSubmit(event) {
    event.preventDefault()
    void askQuestion()
  }

  return (
    <>
      <PageHeader eyebrow="Evidence workspace" title="SOP knowledge assistant" description="Ask a question and review the retrieved project documents supporting the response." />
      <div className="mb-5 flex gap-3 rounded-xl border border-sky-200 bg-sky-50 p-4 text-sm leading-6 text-sky-950">
        <ShieldQuestion className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
        <p>Answers are limited to retrieved ColdChain Sentinel knowledge documents. Project stability values are assumptions, not validated pharmaceutical guidance.</p>
      </div>
      <section className="panel overflow-hidden p-0">
        <div className="flex items-center gap-3 border-b border-slate-100 p-5">
          <span className="grid h-10 w-10 place-items-center rounded-xl bg-teal-50 text-teal-800"><Bot size={20} aria-hidden="true" /></span>
          <div><h2 className="font-bold text-navy-950">Cold-chain evidence assistant</h2><p className="text-xs text-slate-500">Local document retrieval and answer generation</p></div>
          <span className="ml-auto rounded-full bg-teal-50 px-2.5 py-1 text-[11px] font-semibold text-teal-800">DOCUMENT GROUNDED</span>
        </div>
        <div className="grid min-h-[430px] lg:grid-cols-[1fr_300px]">
          <div className="flex flex-col border-b border-slate-100 p-4 sm:p-6 lg:border-b-0 lg:border-r">
            <div className="flex-1 space-y-4" aria-live="polite">
              {loading && <LoadingState label="Searching documents and preparing an answer" />}
              {error && <ErrorState message={error} onRetry={() => void askQuestion()} />}
              {!loading && !error && !result && (
                <EmptyState icon={BookOpenCheck} title="Ask a knowledge question" detail="Responses include citations to retrieved source documents. If the documents do not support an answer, the assistant will abstain." />
              )}
              {result && !loading && (
                <article className={`rounded-xl border p-4 ${result.abstained ? 'border-amber-200 bg-amber-50' : 'border-slate-200 bg-white'}`}>
                  <h3 className="text-xs font-bold uppercase tracking-wide text-slate-500">{result.abstained ? 'Insufficient document evidence' : 'Answer'}</h3>
                  <p className="mt-2 whitespace-pre-wrap text-sm leading-6 text-slate-800">{result.answer}</p>
                  {result.citations.length > 0 && <p className="mt-3 text-xs text-slate-500">Citations: {result.citations.map((citation) => `[${citation.citation_id}]`).join(' ')}</p>}
                </article>
              )}
            </div>
            <form className="mt-4 flex gap-2" onSubmit={handleSubmit}>
              <label className="sr-only" htmlFor="assistant-question">Ask a question</label>
              <input id="assistant-question" className="field-input" value={question} onChange={(event) => setQuestion(event.target.value)} maxLength={2000} placeholder="Ask about a stability rule or SOP" disabled={loading} />
              <button className="button-primary shrink-0" type="submit" disabled={loading || !question.trim()} aria-label="Send question"><Search size={17} /></button>
            </form>
          </div>
          <aside className="bg-slate-50/70 p-5">
            <h3 className="text-sm font-bold text-navy-950">Retrieved sources</h3>
            <p className="mt-1 text-xs leading-5 text-slate-500">Citations are returned only for chunks selected by retrieval and accepted by the answer validator.</p>
            <div className="mt-5 space-y-3">
              {result?.citations?.length ? result.citations.map((citation) => (
                <article key={citation.citation_id} className="rounded-lg border border-slate-200 bg-white p-3">
                  <div className="flex items-start justify-between gap-2">
                    <p className="break-all text-xs font-semibold text-navy-950">[{citation.citation_id}] {citation.source_name}</p>
                    <span className="shrink-0 text-[10px] text-slate-500">{(citation.relevance * 100).toFixed(0)}%</span>
                  </div>
                  <p className="mt-1 break-all text-[11px] text-slate-500">{citation.source_path}</p>
                  {citation.section_title && <p className="mt-1 text-[11px] font-medium text-teal-800">{citation.section_title}</p>}
                  <p className="mt-2 text-xs leading-5 text-slate-600">{citation.excerpt}</p>
                </article>
              )) : (
                <div className="rounded-lg border border-dashed border-slate-300 bg-white p-3 text-xs text-slate-500">No document citations returned</div>
              )}
            </div>
            {result?.retrieval && <p className="mt-4 text-[11px] text-slate-500">Retrieved {result.retrieval.retrieved_count} relevant chunk(s).</p>}
          </aside>
        </div>
      </section>
    </>
  )
}
