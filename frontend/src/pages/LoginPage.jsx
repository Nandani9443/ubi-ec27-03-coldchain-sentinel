import { useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { ArrowRight, LockKeyhole, ThermometerSnowflake } from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'
import { apiErrorMessage } from '../components/AsyncState'

export default function LoginPage() {
  const { user, login, register } = useAuth()
  const navigate = useNavigate()
  const [isRegistering, setIsRegistering] = useState(false)
  const [form, setForm] = useState({ full_name: '', email: '', password: '' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  if (user) return <Navigate to="/" replace />

  async function submit(event) {
    event.preventDefault()
    setError('')
    setBusy(true)
    try {
      if (isRegistering) await register(form)
      else await login(form.email, form.password)
      navigate('/', { replace: true })
    } catch (requestError) {
      setError(apiErrorMessage(requestError))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="min-h-screen bg-white lg:grid lg:grid-cols-[1.05fr_.95fr]">
      <section className="relative hidden overflow-hidden bg-navy-950 p-12 text-white lg:flex lg:flex-col lg:justify-between xl:p-16">
        <div className="absolute -right-28 -top-24 h-96 w-96 rounded-full border border-white/10" /><div className="absolute -bottom-44 -left-28 h-[34rem] w-[34rem] rounded-full border border-white/10" />
        <Link to="/login" className="relative z-10 flex items-center gap-3"><span className="grid h-11 w-11 place-items-center rounded-xl bg-teal-300 text-navy-950"><ThermometerSnowflake size={24} /></span><span><b className="block text-lg">ColdChain Sentinel</b><span className="text-xs tracking-[.2em] text-slate-400">SHIPMENT ASSURANCE</span></span></Link>
        <div className="relative z-10 max-w-xl py-14"><div className="mb-6 inline-flex items-center gap-2 rounded-full border border-teal-300/20 bg-teal-200/10 px-3 py-1.5 text-xs text-teal-100"><span className="h-2 w-2 rounded-full bg-teal-300" /> Evidence-led cold-chain monitoring</div><h1 className="text-4xl font-bold leading-tight xl:text-5xl">Every shipment.<br /><span className="text-teal-300">Every degree.</span><br />Accounted for.</h1><p className="mt-6 max-w-md leading-7 text-slate-300">A shared workspace for shipment visibility, temperature evidence and quality review.</p></div>
        <div className="relative z-10 flex items-center gap-3 text-sm text-slate-400"><LockKeyhole size={16} /> Secure access with role-based QA controls</div>
      </section>
      <section className="flex min-h-screen items-center justify-center px-5 py-10 sm:px-8">
        <div className="w-full max-w-md">
          <div className="mb-10 flex items-center gap-3 lg:hidden"><span className="grid h-10 w-10 place-items-center rounded-xl bg-navy-900 text-teal-300"><ThermometerSnowflake size={22} /></span><b className="text-lg text-navy-950">ColdChain Sentinel</b></div>
          <p className="text-sm font-semibold text-ocean-700">Welcome to your workspace</p>
          <h2 className="mt-2 text-3xl font-bold tracking-tight text-navy-950">{isRegistering ? 'Create your account' : 'Sign in'}</h2>
          <p className="mt-2 text-sm leading-6 text-slate-500">{isRegistering ? 'Public registration creates a standard user account.' : 'Use your ColdChain Sentinel account to continue.'}</p>
          <form className="mt-8 space-y-5" onSubmit={submit}>
            {isRegistering && <label className="field-label">Full name<input className="field-input" autoComplete="name" required maxLength={200} value={form.full_name} onChange={(event) => setForm({ ...form, full_name: event.target.value })} /></label>}
            <label className="field-label">Email address<input className="field-input" type="email" autoComplete="username" required value={form.email} onChange={(event) => setForm({ ...form, email: event.target.value })} /></label>
            <label className="field-label">Password<input className="field-input" type="password" autoComplete={isRegistering ? 'new-password' : 'current-password'} required minLength={isRegistering ? 12 : undefined} value={form.password} onChange={(event) => setForm({ ...form, password: event.target.value })} /><span className="mt-1 block text-xs font-normal text-slate-400">{isRegistering ? 'Use 12–128 characters.' : 'Your account password is sent only to the API over your configured connection.'}</span></label>
            {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800" role="alert">{error}</div>}
            <button className="button-primary w-full" disabled={busy}>{busy ? 'Please wait…' : isRegistering ? 'Create standard account' : 'Sign in'}<ArrowRight size={17} /></button>
          </form>
          <p className="mt-6 text-center text-sm text-slate-500">{isRegistering ? 'Already registered?' : 'Need a standard user account?'} <button className="font-semibold text-ocean-700 hover:underline" onClick={() => { setError(''); setIsRegistering(!isRegistering) }}>{isRegistering ? 'Sign in' : 'Register'}</button></p>
          <p className="mt-10 text-center text-xs leading-5 text-slate-400">QA approval permissions are assigned by administrators. Registration cannot create an approver account.</p>
        </div>
      </section>
    </div>
  )
}
