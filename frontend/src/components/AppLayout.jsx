import { useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router-dom'
import {
  Activity, Bell, ChevronDown, ClipboardCheck, LayoutDashboard, Menu,
  MessageCircle, Package, ShieldCheck, Thermometer, Upload, X,
} from 'lucide-react'
import { useAuth } from '../contexts/AuthContext'

const links = [
  { to: '/', label: 'Overview', icon: LayoutDashboard, end: true },
  { to: '/shipments', label: 'Shipments', icon: Package },
  { to: '/dispositions', label: 'Disposition review', icon: ClipboardCheck },
  { to: '/assistant', label: 'SOP assistant', icon: MessageCircle },
  { to: '/uploads', label: 'Logger uploads', icon: Upload },
]

const titles = {
  '/': 'Shipment overview',
  '/shipments': 'Shipment directory',
  '/dispositions': 'Disposition review',
  '/assistant': 'SOP knowledge assistant',
  '/uploads': 'Logger file intake',
}

function Sidebar({ close }) {
  const { user } = useAuth()
  return (
    <aside className="flex h-full flex-col bg-navy-950 text-white">
      <div className="flex h-[76px] items-center gap-3 border-b border-white/10 px-5">
        <span className="grid h-10 w-10 place-items-center rounded-xl bg-teal-400 text-navy-950"><Thermometer size={22} strokeWidth={2.5} /></span>
        <div><div className="font-bold tracking-tight">ColdChain</div><div className="text-xs text-slate-400">SENTINEL</div></div>
      </div>
      <div className="px-5 pb-3 pt-7 text-[10px] font-bold uppercase tracking-[0.18em] text-slate-500">Workspace</div>
      <nav className="space-y-1 px-3" aria-label="Main navigation">
        {links.map(({ to, label, icon: Icon, end }) => (
          <NavLink key={to} to={to} end={end} onClick={close} className={({ isActive }) => `nav-link ${isActive ? 'nav-link-active' : ''}`}>
            <Icon size={18} aria-hidden="true" /><span>{label}</span>
          </NavLink>
        ))}
      </nav>
      <div className="mt-auto p-4">
        <div className="rounded-xl border border-white/10 bg-white/5 p-3">
          <div className="flex items-center gap-2 text-xs font-semibold text-teal-200"><ShieldCheck size={15} /> QA workflow</div>
          <p className="mt-2 text-xs leading-5 text-slate-400">Final shipment disposition remains with an authorized approver.</p>
        </div>
        <div className="mt-4 flex items-center gap-3 border-t border-white/10 pt-4">
          <div className="grid h-9 w-9 place-items-center rounded-full bg-ocean-600 text-sm font-bold">{user?.full_name?.slice(0, 1)?.toUpperCase() || 'U'}</div>
          <div className="min-w-0 flex-1"><div className="truncate text-sm font-semibold">{user?.full_name}</div><div className="text-xs text-slate-400">{user?.role?.replaceAll('_', ' ')}</div></div>
        </div>
      </div>
    </aside>
  )
}

function Topbar({ onMenu }) {
  const { user, logout } = useAuth()
  const location = useLocation()
  const title = location.pathname.startsWith('/shipments/') ? 'Shipment details' : (titles[location.pathname] || 'ColdChain Sentinel')
  return (
    <header className="sticky top-0 z-20 flex h-[76px] items-center justify-between border-b border-slate-200 bg-white/95 px-4 backdrop-blur sm:px-8">
      <div className="flex min-w-0 items-center gap-3">
        <button onClick={onMenu} className="icon-button lg:hidden" aria-label="Open navigation"><Menu size={20} /></button>
        <div className="min-w-0"><p className="text-xs text-slate-400">ColdChain Sentinel / Workspace</p><h2 className="truncate text-sm font-semibold text-navy-950 sm:text-base">{title}</h2></div>
      </div>
      <div className="flex items-center gap-2 sm:gap-4">
        <span className="hidden rounded-full bg-teal-50 px-3 py-1.5 text-xs font-semibold text-teal-800 sm:inline-flex"><Activity size={14} className="mr-1.5" /> Monitoring workspace</span>
        <button className="icon-button relative hidden sm:inline-flex" aria-label="Notifications"><Bell size={18} /><span className="absolute right-2 top-2 h-1.5 w-1.5 rounded-full bg-teal-500" /></button>
        <div className="hidden text-right md:block"><div className="max-w-40 truncate text-xs font-semibold text-slate-700">{user?.email}</div><div className="text-[11px] text-slate-400">{user?.role?.replaceAll('_', ' ')}</div></div>
        <button className="button-quiet" onClick={() => logout().catch(() => {})}><span className="hidden sm:inline">Sign out</span><ChevronDown size={15} className="sm:hidden" /></button>
      </div>
    </header>
  )
}

export default function AppLayout() {
  const [menuOpen, setMenuOpen] = useState(false)
  return (
    <div className="min-h-screen bg-canvas lg:flex">
      <div className="hidden w-[250px] shrink-0 lg:fixed lg:inset-y-0 lg:block"><Sidebar /></div>
      {menuOpen && <div className="fixed inset-0 z-40 lg:hidden"><button className="absolute inset-0 bg-navy-950/50" onClick={() => setMenuOpen(false)} aria-label="Close navigation overlay" /><div className="relative h-full w-[280px] max-w-[85vw]"><button className="absolute right-2 top-5 z-10 rounded-lg p-2 text-white" onClick={() => setMenuOpen(false)} aria-label="Close navigation"><X size={20} /></button><Sidebar close={() => setMenuOpen(false)} /></div></div>}
      <div className="min-w-0 flex-1 lg:ml-[250px]"><Topbar onMenu={() => setMenuOpen(true)} /><main className="mx-auto w-full max-w-[1600px] p-4 sm:p-6 lg:p-8"><Outlet /></main></div>
    </div>
  )
}
