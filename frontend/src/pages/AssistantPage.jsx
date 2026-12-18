import { useState } from 'react'
import { Bot, BookOpenCheck, Search, ShieldQuestion } from 'lucide-react'
import PageHeader from '../components/PageHeader'
import { EmptyState } from '../components/AsyncState'

export default function AssistantPage() {
  const [question, setQuestion] = useState('')
  return (
    <>
      <PageHeader eyebrow="Evidence workspace" title="SOP knowledge assistant" description="A conversational panel is prepared for grounded SOP and stability-document answers with source citations and agent-step traces." />
      <div className="mb-5 flex gap-3 rounded-xl border border-sky-200 bg-sky-50 p-4 text-sm leading-6 text-sky-950"><ShieldQuestion className="mt-0.5 h-5 w-5 shrink-0" /><p>The backend does not currently expose a retrieval or assistant endpoint. This screen will not generate answers, citations, or agent traces until that service is implemented.</p></div>
      <section className="panel overflow-hidden p-0">
        <div className="flex items-center gap-3 border-b border-slate-100 p-5"><span className="grid h-10 w-10 place-items-center rounded-xl bg-teal-50 text-teal-800"><Bot size={20} /></span><div><h2 className="font-bold text-navy-950">Cold-chain evidence assistant</h2><p className="text-xs text-slate-500">No connected knowledge source</p></div><span className="ml-auto rounded-full bg-slate-100 px-2.5 py-1 text-[11px] font-semibold text-slate-600">OFFLINE</span></div>
        <div className="grid min-h-[430px] lg:grid-cols-[1fr_280px]">
          <div className="flex flex-col border-b border-slate-100 p-4 sm:p-6 lg:border-b-0 lg:border-r">
            <div className="flex-1"><EmptyState icon={BookOpenCheck} title="No answers are available yet" detail="The RAG search and chat API has not been implemented. When connected, answers will be grounded in retrieved SOP and product stability documents." /></div>
            <form className="mt-4 flex gap-2" onSubmit={(event) => event.preventDefault()}><label className="sr-only" htmlFor="assistant-question">Ask a question</label><input id="assistant-question" className="field-input" disabled value={question} onChange={(event) => setQuestion(event.target.value)} placeholder="Assistant unavailable until API integration" /><button className="button-primary shrink-0" disabled aria-label="Send question"><Search size={17} /></button></form>
          </div>
          <aside className="bg-slate-50/70 p-5"><h3 className="text-sm font-bold text-navy-950">Sources & steps</h3><p className="mt-1 text-xs leading-5 text-slate-500">Citation and execution trace panels are reserved for data returned by the future assistant API.</p><div className="mt-5 space-y-3"><div className="rounded-lg border border-dashed border-slate-300 bg-white p-3 text-xs text-slate-500">No document citations returned</div><div className="rounded-lg border border-dashed border-slate-300 bg-white p-3 text-xs text-slate-500">No agent steps returned</div></div></aside>
        </div>
      </section>
    </>
  )
}
