import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import SparkChart from './components/SparkChart.jsx'

const LED_BADGES = {
  '0,1,0': { label: 'Normal', color: 'var(--sage)', bg: 'var(--sage-bg)', border: 'var(--sage-border)', dot: '#16A34A' },
  '1,1,0': { label: 'Due Soon', color: 'var(--ochre)', bg: 'var(--ochre-bg)', border: 'var(--ochre-border)', dot: '#D97706' },
  '1,0,0': { label: 'Overdue', color: 'var(--crimson)', bg: 'var(--crimson-bg)', border: 'var(--crimson-border)', dot: '#DC2626' },
  '0,0,1': { label: 'Awaiting Sign-off', color: 'var(--indigo)', bg: 'var(--indigo-bg)', border: 'var(--indigo-border)', dot: '#2563EB' },
}

const ROLES = ['Supervisor', 'Technician', 'Operator', 'Admin']
const TABS = ['Atelier Floor', 'Work Orders', 'Telemetry & KPIs', 'Machines & Audit']

async function apiFetch(url, options = {}) {
  const res = await fetch(url, {
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`)
  }
  return data
}

export default function App() {
  const [tab, setTab] = useState('Atelier Floor')
  const [role, setRole] = useState('Supervisor')
  const [selectedUserId, setSelectedUserId] = useState('SUP-01')

  const [overview, setOverview] = useState(null)
  const [telemetry, setTelemetry] = useState([])
  const [workOrders, setWorkOrders] = useState([])
  const [kpis, setKpis] = useState(null)
  const [assets, setAssets] = useState({ machines: [], plans: [], history: [], runtime_log: [] })
  const [toast, setToast] = useState(null)

  // RFID live state & modal
  const [rfidLatest, setRfidLatest] = useState({ scan: null, stations: [] })
  const [rfidTags, setRfidTags] = useState([])
  const [rfidModalOpen, setRfidModalOpen] = useState(false)
  const [newRfidTag, setNewRfidTag] = useState({ tag_uid: '', target: 'ST-01', label: '' })
  const lastSeenScanIdRef = useRef(null)
  const rfidInitializedRef = useRef(false)

  // Work Order UI state
  const [woFilter, setWoFilter] = useState('active')
  const [selectedWoId, setSelectedWoId] = useState(null)
  const [openPlanId, setOpenPlanId] = useState('')
  const [assignTechId, setAssignTechId] = useState('TECH-01')
  const [compNotes, setCompNotes] = useState('')
  const [verifyDoneText, setVerifyDoneText] = useState('')
  const [labourHours, setLabourHours] = useState('0.5')
  const [labourRate, setLabourRate] = useState('250')
  const [partsCost, setPartsCost] = useState('150')
  const [showAdvancedWo, setShowAdvancedWo] = useState(false)
  const [deferReason, setDeferReason] = useState('')
  const [deferDate, setDeferDate] = useState(() => {
    const d = new Date(Date.now() + 2 * 86400000)
    return d.toISOString().slice(0, 10)
  })
  const [cancelReason, setCancelReason] = useState('')

  // Asset / Plan form state
  const [newMachine, setNewMachine] = useState({
    machine_id: '',
    name: '',
    type: 'Sewing',
    department: 'Atelier Line B',
    location: 'Bay 4',
  })
  const [newPlan, setNewPlan] = useState({
    plan_id: '',
    machine_id: 'ST-01',
    activity: '',
    hour_interval: '2.5',
    day_interval: '0',
    warning_threshold: '0.75',
  })

  const showToast = useCallback((msg) => {
    setToast(msg)
    setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 3200)
  }, [])

  const loadAll = useCallback(async () => {
    try {
      const [ov, tel, wos, kpiData, assetData, tagsData] = await Promise.all([
        apiFetch('/api/overview'),
        apiFetch('/api/telemetry?limit=100'),
        apiFetch('/api/work-orders'),
        apiFetch('/api/kpis'),
        apiFetch('/api/assets'),
        apiFetch('/api/rfid/tags'),
      ])
      setOverview(ov)
      setTelemetry(tel.items || [])
      setWorkOrders(wos.items || [])
      setKpis(kpiData)
      setAssets(assetData)
      setRfidTags(tagsData.items || [])
    } catch (err) {
      showToast(err.message)
    }
  }, [showToast])

  const pollRfidLatest = useCallback(async () => {
    try {
      const data = await apiFetch('/api/rfid/latest')
      setRfidLatest(data)
      const scanId = data?.scan?.scan_id ?? null
      if (!rfidInitializedRef.current) {
        lastSeenScanIdRef.current = scanId
        rfidInitializedRef.current = true
        // If a card was tapped within the last 5 seconds right as the page opened, show it
        if (data?.scan?.timestamp) {
          const ageMs = Date.now() - Date.parse(data.scan.timestamp)
          if (!Number.isNaN(ageMs) && ageMs >= 0 && ageMs <= 5000) {
            setRfidModalOpen(true)
          }
        }
        return
      }
      if (scanId !== null && (lastSeenScanIdRef.current === null || scanId > lastSeenScanIdRef.current)) {
        lastSeenScanIdRef.current = scanId
        setRfidModalOpen(true)
      }
    } catch {
      // Keep polling silently
    }
  }, [])

  useEffect(() => {
    loadAll()
    const timer = setInterval(loadAll, 1500)
    return () => clearInterval(timer)
  }, [loadAll])

  useEffect(() => {
    pollRfidLatest()
    const rfidTimer = setInterval(pollRfidLatest, 1000)
    return () => clearInterval(rfidTimer)
  }, [pollRfidLatest])

  const technicians = overview?.technicians || []

  // Distinct active user choices prioritizing role, while always showing Tripti, Ambika, Rituraj
  const userOptions = useMemo(() => {
    const matching = technicians.filter((t) => t.role === role)
    const rest = technicians.filter((t) => t.role !== role)
    return [...matching, ...rest]
  }, [technicians, role])

  const activeUser = useMemo(() => {
    return (
      technicians.find((t) => t.technician_id === selectedUserId) ||
      userOptions[0] || { technician_id: 'SUP-01', name: 'Tripti', role: 'Supervisor' }
    )
  }, [technicians, userOptions, selectedUserId])

  useEffect(() => {
    const match = technicians.find((t) => t.role === role)
    if (match) setSelectedUserId(match.technician_id)
  }, [role, technicians])

  const handleCommand = async (machineId, command, msg) => {
    try {
      await apiFetch('/api/command', {
        method: 'POST',
        body: JSON.stringify({ machine_id: machineId, command }),
      })
      if (msg) showToast(msg)
      setTimeout(loadAll, 250)
    } catch (err) {
      showToast(err.message)
    }
  }

  const filteredWos = useMemo(() => {
    if (woFilter === 'active') {
      return workOrders.filter((w) => !['Completed', 'Cancelled'].includes(w.status))
    }
    if (woFilter === 'awaiting') {
      return workOrders.filter((w) => w.status === 'Awaiting Verification')
    }
    if (woFilter === 'completed') {
      return workOrders.filter((w) => w.status === 'Completed')
    }
    return workOrders
  }, [workOrders, woFilter])

  const selectedWo = useMemo(() => {
    return (
      filteredWos.find((w) => w.work_order_id === selectedWoId) ||
      filteredWos[0] ||
      null
    )
  }, [filteredWos, selectedWoId])

  useEffect(() => {
    if (selectedWo) {
      setVerifyDoneText(`Completed ${selectedWo.activity} and verified safety guards.`)
    }
  }, [selectedWo?.work_order_id])

  const staleStations = (overview?.stations || []).filter((s) => s.stale)
  const safetyTrip = overview?.safety_trip || { active: false, reasons: [] }
  const isSupervisor = role === 'Supervisor' || role === 'Admin'
  const isMock = (overview?.hardware_mode || 'mock').toLowerCase() === 'mock'
  const anyMuted = (overview?.stations || []).some((s) => Number(s.buzzer_muted) === 1)

  const handleOpenPreventiveWo = async () => {
    const targetPlan = openPlanId || assets.plans[0]?.plan_id
    if (!targetPlan) return
    try {
      const res = await apiFetch('/api/work-orders/open', {
        method: 'POST',
        body: JSON.stringify({ plan_id: targetPlan }),
      })
      showToast(`Opened Work Order ${res.work_order_id}`)
      setSelectedWoId(res.work_order_id)
      loadAll()
    } catch (err) {
      showToast(err.message)
    }
  }

  const handleWoAction = async (path, payload, successMsg) => {
    try {
      await apiFetch(path, { method: 'POST', body: JSON.stringify(payload || {}) })
      showToast(successMsg)
      loadAll()
    } catch (err) {
      showToast(err.message)
    }
  }

  const handleAddMachine = async (e) => {
    e.preventDefault()
    try {
      await apiFetch('/api/machines', {
        method: 'POST',
        body: JSON.stringify({ ...newMachine, role }),
      })
      showToast(`Registered ${newMachine.machine_id}`)
      setNewMachine({ machine_id: '', name: '', type: 'Sewing', department: 'Atelier Line B', location: 'Bay 4' })
      loadAll()
    } catch (err) {
      showToast(err.message)
    }
  }

  const handleAddPlan = async (e) => {
    e.preventDefault()
    try {
      await apiFetch('/api/plans', {
        method: 'POST',
        body: JSON.stringify({ ...newPlan, role }),
      })
      showToast(`Saved plan ${newPlan.plan_id}`)
      setNewPlan({ ...newPlan, plan_id: '', activity: '' })
      loadAll()
    } catch (err) {
      showToast(err.message)
    }
  }

  const handleRegisterRfidTag = async (e) => {
    e.preventDefault()
    try {
      const res = await apiFetch('/api/rfid/tags', {
        method: 'POST',
        body: JSON.stringify(newRfidTag),
      })
      showToast(`Registered RFID card ${res.tag_uid} → ${res.target}`)
      setNewRfidTag({ tag_uid: '', target: 'ST-01', label: '' })
      loadAll()
    } catch (err) {
      showToast(err.message)
    }
  }

  return (
    <div className="app-shell">
      {/* Editorial Atelier Masthead */}
      <header className="masthead">
        <div>
          <div className="masthead-eyebrow">Apparel Workshop · Preventive Care</div>
          <h1 className="masthead-title">Atelier Machine &amp; Compliance Console</h1>
        </div>

        <div className="masthead-controls">
          <select
            className="select-pill"
            aria-label="Role"
            value={role}
            onChange={(e) => setRole(e.target.value)}
          >
            {ROLES.map((r) => (
              <option key={r} value={r}>{r}</option>
            ))}
          </select>

          <select
            className="select-pill"
            aria-label="Active User"
            value={activeUser.technician_id}
            onChange={(e) => setSelectedUserId(e.target.value)}
          >
            {userOptions.map((u) => (
              <option key={u.technician_id} value={u.technician_id}>
                {u.name} ({u.role})
              </option>
            ))}
          </select>

          <span className="mode-tag">
            {(overview?.hardware_mode || 'mock').toUpperCase()} · {overview?.time_scale ?? 360}x
          </span>

          <button
            className="rfid-badge-btn"
            title="View latest RFID card scan"
            onClick={() => {
              if (rfidLatest?.scan) {
                setRfidModalOpen(true)
              } else {
                showToast('No RFID card scanned yet')
              }
            }}
          >
            {rfidLatest?.scan
              ? `Last RFID Tap: ${rfidLatest.scan.tag_uid} (${rfidLatest.scan.target})`
              : 'Last RFID Tap: None'}
          </button>

          <button
            className="btn btn-soft btn-sm"
            onClick={() =>
              handleCommand(
                'ALL',
                anyMuted ? 'UNMUTE_BUZZER' : 'MUTE_BUZZER',
                anyMuted ? 'Buzzer armed' : 'Buzzer muted',
              )
            }
          >
            {anyMuted ? 'Unmute Buzzer' : 'Mute Buzzer'}
          </button>
        </div>
      </header>

      {/* Clean Navigation */}
      <nav className="nav-bar">
        {TABS.map((t) => (
          <button
            key={t}
            className={`nav-tab ${tab === t ? 'active' : ''}`}
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
      </nav>

      {/* Stale & Safety Banners */}
      {staleStations.length > 0 && (
        <div className="banner banner-danger">
          <div>
            <strong>Hardware Disconnected / Stale Data:</strong>{' '}
            {staleStations
              .map((s) => `${s.machine_id} (${s.heartbeat_age_sec !== null ? `${s.heartbeat_age_sec}s ago` : 'never'})`)
              .join(', ')}{' '}
            — ensure <code>python hardware_daemon.py</code> is running.
          </div>
        </div>
      )}

      {safetyTrip.active && (
        <div className="banner banner-warn">
          <div>
            <strong>Safety Interlock Latched:</strong> {(safetyTrip.reasons || []).join(' · ')}
          </div>
          {isSupervisor ? (
            <button
              className="btn btn-terracotta btn-sm"
              onClick={() =>
                handleCommand('ST-01', 'RESET_SAFETY_INTERLOCK', 'Safety interlock reset requested')
              }
            >
              Reset Safety Interlock
            </button>
          ) : (
            <span style={{ fontSize: '0.82rem', fontWeight: 600 }}>Supervisor sign-off needed</span>
          )}
        </div>
      )}

      {/* TAB 1: ATELIER FLOOR */}
      {tab === 'Atelier Floor' && (
        <>
          <div className="stations-grid">
            {(overview?.stations || []).map((st) => {
              const ledKey = `${st.led_r},${st.led_g},${st.led_b}`
              const badge = LED_BADGES[ledKey] || LED_BADGES['0,1,0']
              const runLabel = st.stale ? 'Stale' : st.is_running ? 'Running' : 'Stopped'
              const primaryPlan = st.plans?.[0]
              const ratio = primaryPlan
                ? Math.min(100, Math.round(Math.max(primaryPlan.hour_ratio, primaryPlan.day_ratio) * 100))
                : 0

              return (
                <div className="card station-card" key={st.machine_id}>
                  <div className="station-ribbon" style={{ background: badge.dot }} />

                  <div className="station-head">
                    <div>
                      <div className="station-id">{st.machine_id} · {st.type}</div>
                      <h2 className="station-name">{st.name}</h2>
                      <div className="station-location">{st.department} · {st.location}</div>
                    </div>

                    <span
                      className="pill-status"
                      style={{ color: badge.color, background: badge.bg, borderColor: badge.border }}
                    >
                      <span className="pill-dot" style={{ background: badge.dot }} />
                      {badge.label}
                    </span>
                  </div>

                  <div className="station-metrics">
                    <div>
                      <div className="metric-label">Machine State</div>
                      <div
                        className="metric-value"
                        style={{ color: st.is_running && !st.stale ? 'var(--sage)' : 'var(--ink)' }}
                      >
                        {runLabel}
                      </div>
                    </div>
                    <div>
                      <div className="metric-label">Operating Hours</div>
                      <div className="metric-value">{Number(st.accumulated_hours).toFixed(3)} h</div>
                    </div>
                  </div>

                  {primaryPlan && (
                    <div className="plan-block">
                      <div className="plan-row">
                        <span style={{ fontWeight: 500, color: 'var(--ink)' }}>{primaryPlan.activity}</span>
                        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '0.78rem' }}>{ratio}%</span>
                      </div>
                      <div className="progress-track">
                        <div
                          className="progress-fill"
                          style={{ width: `${ratio}%`, background: badge.dot }}
                        />
                      </div>
                      <div style={{ fontSize: '0.76rem', color: 'var(--ink-muted)' }}>
                        {primaryPlan.summary}
                      </div>
                    </div>
                  )}

                  {isMock && (
                    <div className="station-actions">
                      <button
                        className={`btn ${st.is_running ? 'btn-soft' : 'btn-primary'}`}
                        onClick={() =>
                          handleCommand(st.machine_id, 'RUN_STOP', `${st.machine_id} toggled`)
                        }
                      >
                        {st.is_running ? 'Stop Machine' : 'Start Machine'}
                      </button>
                      <button
                        className="btn"
                        onClick={() =>
                          handleCommand(st.machine_id, 'DONE', `Marked ${st.machine_id} Done`)
                        }
                      >
                        Mark Done
                      </button>
                    </div>
                  )}

                  <div className="station-footer">
                    <span>
                      {st.heartbeat_age_sec !== null ? `Heartbeat ${st.heartbeat_age_sec}s ago` : 'No signal'}
                    </span>
                    <span>
                      {st.machine_id === 'ST-01'
                        ? `Relay ${st.relay_active ? 'ON' : 'OFF'} · NPN ${st.motor_active ? 'ON' : 'OFF'}`
                        : `Buzzer ${st.buzzer_muted ? 'Muted' : 'Armed'}`}
                    </span>
                  </div>
                </div>
              )
            })}
          </div>

          <div className="two-col">
            <div className="card">
              <h3 className="section-heading">Circuit &amp; Local OLED Readout</h3>
              <p className="section-sub">Live bench telemetry sampled every second across DS18B20, INA219, and MPU6050.</p>

              <div className="readout-row">
                <div className="readout-tile">
                  <div className="metric-label">Temperature</div>
                  <div className="metric-value">
                    {overview?.latest_telemetry?.temp_c != null
                      ? `${Number(overview.latest_telemetry.temp_c).toFixed(1)} °C`
                      : '—'}
                  </div>
                </div>
                <div className="readout-tile">
                  <div className="metric-label">Motor Current</div>
                  <div className="metric-value">
                    {overview?.latest_telemetry?.current_ma != null
                      ? `${Number(overview.latest_telemetry.current_ma).toFixed(0)} mA`
                      : '—'}
                  </div>
                </div>
                <div className="readout-tile">
                  <div className="metric-label">Vibration</div>
                  <div className="metric-value">
                    {overview?.latest_telemetry?.accel_rms_g != null
                      ? `${Number(overview.latest_telemetry.accel_rms_g).toFixed(3)} g`
                      : '—'}
                  </div>
                </div>
              </div>

              <div className="oled-frame">
                <div className="oled-caption">SSD1306 · 128×64 I2C (0x3C)</div>
                <div className="oled-screen">
                  {(overview?.oled_frame?.lines?.length
                    ? overview.oled_frame.lines
                    : ['Waiting for hardware_daemon.py...']
                  ).map((line, i) => (
                    <div key={i}>{line}</div>
                  ))}
                </div>
              </div>
            </div>

            <div className="card">
              <h3 className="section-heading">Sensor Health &amp; Bench Simulation</h3>
              <p className="section-sub">
                Cutoffs: Temp ≥ {overview?.limits?.max_temp_c ?? 60}°C · Sustained ≥ {overview?.limits?.max_motor_current_ma ?? 600} mA · Short ≥ {overview?.limits?.hard_overcurrent_ma ?? 1200} mA
              </p>

              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, marginBottom: 24 }}>
                {Object.entries(overview?.sensor_health || {}).map(([name, status]) => {
                  const ok = String(status).startsWith('OK')
                  return (
                    <span
                      key={name}
                      className="pill-status"
                      style={{
                        color: ok ? 'var(--sage)' : 'var(--ochre)',
                        background: ok ? 'var(--sage-bg)' : 'var(--ochre-bg)',
                        borderColor: ok ? 'var(--sage-border)' : 'var(--ochre-border)',
                      }}
                    >
                      {name.toUpperCase()}: {status}
                    </span>
                  )
                })}
              </div>

              {isMock && (
                <>
                  <div style={{ fontSize: '0.82rem', fontWeight: 600, color: 'var(--ink-secondary)', marginBottom: 12 }}>
                    Simulate Hardware Faults
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12 }}>
                    <button
                      className="btn btn-sm"
                      onClick={() => handleCommand('ST-01', 'INJECT_OVER_TEMP', 'Over-temperature injected')}
                    >
                      Inject Over-Temp
                    </button>
                    <button
                      className="btn btn-sm"
                      onClick={() => handleCommand('ST-01', 'INJECT_OVER_CURRENT', 'Over-current injected')}
                    >
                      Inject Over-Current
                    </button>
                    <button
                      className="btn btn-soft btn-sm"
                      onClick={() => handleCommand('ST-01', 'CLEAR_FAULTS', 'Simulated faults cleared')}
                    >
                      Clear Sim Faults
                    </button>
                    <button
                      className="btn btn-sm"
                      onClick={() => handleCommand('E1:E9:16:06', 'SIMULATE_RFID', 'Simulated RFID tap E1:E9:16:06')}
                    >
                      Tap Card E1:E9:16:06
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>
        </>
      )}

      {/* TAB 2: WORK ORDERS */}
      {tab === 'Work Orders' && (
        <>
          <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'center', gap: 16, marginBottom: 22 }}>
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
              {[
                ['active', 'Active Tasks'],
                ['awaiting', 'Awaiting Sign-off'],
                ['completed', 'Completed'],
                ['all', 'All History'],
              ].map(([key, label]) => (
                <button
                  key={key}
                  className={`btn btn-sm ${woFilter === key ? 'btn-primary' : 'btn-soft'}`}
                  onClick={() => setWoFilter(key)}
                >
                  {label}
                </button>
              ))}
            </div>

            {isSupervisor && assets.plans.length > 0 && (
              <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                <select
                  className="select-pill"
                  value={openPlanId || assets.plans[0]?.plan_id}
                  onChange={(e) => setOpenPlanId(e.target.value)}
                >
                  {assets.plans.filter((p) => p.active_flag).map((p) => (
                    <option key={p.plan_id} value={p.plan_id}>
                      {p.machine_id} · {p.activity}
                    </option>
                  ))}
                </select>
                <button className="btn btn-primary btn-sm" onClick={handleOpenPreventiveWo}>
                  Open Preventive Task
                </button>
              </div>
            )}
          </div>

          <div className="wo-split">
            <div>
              {filteredWos.length === 0 ? (
                <div className="card">
                  <div className="section-heading" style={{ fontSize: '1.25rem' }}>No Work Orders</div>
                  <div className="section-sub" style={{ marginBottom: 0 }}>
                    Tasks appear automatically when a station reaches due/overdue, or you can open one above.
                  </div>
                </div>
              ) : (
                filteredWos.map((wo) => (
                  <div
                    key={wo.work_order_id}
                    className={`wo-item ${selectedWo?.work_order_id === wo.work_order_id ? 'selected' : ''}`}
                    onClick={() => setSelectedWoId(wo.work_order_id)}
                  >
                    <div>
                      <div style={{ fontFamily: 'var(--font-mono)', fontSize: '0.75rem', color: 'var(--ink-muted)' }}>
                        {wo.work_order_id} · {wo.machine_id} ({wo.machine_name})
                      </div>
                      <div style={{ fontSize: '1.02rem', fontWeight: 600, margin: '4px 0' }}>
                        {wo.activity}
                      </div>
                      <div style={{ fontSize: '0.80rem', color: 'var(--ink-secondary)' }}>
                        {wo.assigned_name ? `Assigned to ${wo.assigned_name}` : 'Unassigned'} · Priority: {wo.priority}
                      </div>
                    </div>
                    <span className="mode-tag">{wo.status}</span>
                  </div>
                ))
              )}
            </div>

            {selectedWo && (
              <div className="card">
                <div className="station-id">{selectedWo.work_order_id} · {selectedWo.machine_id}</div>
                <h3 className="section-heading" style={{ marginTop: 4 }}>{selectedWo.activity}</h3>
                <p className="section-sub">
                  Status: <strong>{selectedWo.status}</strong> · Due: {new Date(selectedWo.due_at).toLocaleString()}
                </p>

                {!['Completed', 'Cancelled'].includes(selectedWo.status) && (
                  <div className="form-grid">
                    {/* Assign & Submit Completion */}
                    <div style={{ display: 'flex', gap: 10 }}>
                      <select
                        className="select-pill"
                        style={{ flex: 1 }}
                        value={assignTechId}
                        onChange={(e) => setAssignTechId(e.target.value)}
                      >
                        {technicians.map((t) => (
                          <option key={t.technician_id} value={t.technician_id}>
                            {t.name} ({t.role})
                          </option>
                        ))}
                      </select>
                      <button
                        className="btn btn-sm"
                        onClick={() =>
                          handleWoAction(
                            `/api/work-orders/${selectedWo.work_order_id}/assign`,
                            { technician_id: assignTechId },
                            'Technician assigned',
                          )
                        }
                      >
                        Assign
                      </button>
                    </div>

                    {selectedWo.status !== 'Awaiting Verification' && (
                      <>
                        <div>
                          <label className="field-label">Technician Completion Notes</label>
                          <input
                            className="input-field"
                            style={{ width: '100%' }}
                            placeholder="Optional maintenance observations..."
                            value={compNotes}
                            onChange={(e) => setCompNotes(e.target.value)}
                          />
                        </div>
                        <button
                          className="btn btn-primary"
                          onClick={() =>
                            handleWoAction(
                              `/api/work-orders/${selectedWo.work_order_id}/submit`,
                              { submitted_by: activeUser.name, work_notes: compNotes },
                              'Submitted for Supervisor verification (clock not reset yet)',
                            )
                          }
                        >
                          Submit Completion (Awaiting Verification)
                        </button>
                      </>
                    )}

                    {/* Supervisor Verification Gate */}
                    {selectedWo.status === 'Awaiting Verification' && (
                      <div style={{ paddingTop: 14, borderTop: '1px dashed var(--stitch-border)' }}>
                        <div style={{ fontWeight: 700, marginBottom: 10, color: 'var(--denim)' }}>
                          Supervisor Sign-Off &amp; Cost Entry
                        </div>
                        {!isSupervisor ? (
                          <div style={{ fontSize: '0.84rem', color: 'var(--ochre)' }}>
                            Switch Role to Supervisor (e.g. Tripti) to verify and reset maintenance intervals.
                          </div>
                        ) : (
                          <div className="form-grid">
                            <div>
                              <label className="field-label">Verified Work Done</label>
                              <textarea
                                className="input-field"
                                rows={2}
                                style={{ width: '100%' }}
                                value={verifyDoneText}
                                onChange={(e) => setVerifyDoneText(e.target.value)}
                              />
                            </div>
                            <div className="form-row-3">
                              <div>
                                <label className="field-label">Hours</label>
                                <input
                                  type="number"
                                  step="0.25"
                                  className="input-field"
                                  style={{ width: '100%' }}
                                  value={labourHours}
                                  onChange={(e) => setLabourHours(e.target.value)}
                                />
                              </div>
                              <div>
                                <label className="field-label">Rate (₹/hr)</label>
                                <input
                                  type="number"
                                  step="25"
                                  className="input-field"
                                  style={{ width: '100%' }}
                                  value={labourRate}
                                  onChange={(e) => setLabourRate(e.target.value)}
                                />
                              </div>
                              <div>
                                <label className="field-label">Parts (₹)</label>
                                <input
                                  type="number"
                                  step="10"
                                  className="input-field"
                                  style={{ width: '100%' }}
                                  value={partsCost}
                                  onChange={(e) => setPartsCost(e.target.value)}
                                />
                              </div>
                            </div>
                            <button
                              className="btn btn-primary"
                              onClick={() =>
                                handleWoAction(
                                  `/api/work-orders/${selectedWo.work_order_id}/verify`,
                                  {
                                    verified_by: activeUser.name,
                                    work_done: verifyDoneText,
                                    labour_hours: Number(labourHours),
                                    labour_rate: Number(labourRate),
                                    parts_cost: Number(partsCost),
                                    verifier_role: role,
                                  },
                                  'Verified & closed — maintenance clock reset',
                                )
                              }
                            >
                              Verify &amp; Close Task
                            </button>
                          </div>
                        )}
                      </div>
                    )}

                    {/* Collapsible Defer / Cancel */}
                    {isSupervisor && (
                      <div style={{ paddingTop: 12, borderTop: '1px dashed var(--stitch-border)' }}>
                        <button
                          className="btn btn-soft btn-sm"
                          onClick={() => setShowAdvancedWo((v) => !v)}
                        >
                          {showAdvancedWo ? 'Hide Defer / Cancel' : 'Defer or Cancel Task'}
                        </button>

                        {showAdvancedWo && (
                          <div className="form-grid" style={{ marginTop: 14 }}>
                            <div>
                              <label className="field-label">Deferral Reason</label>
                              <input
                                className="input-field"
                                style={{ width: '100%', marginBottom: 8 }}
                                value={deferReason}
                                onChange={(e) => setDeferReason(e.target.value)}
                                placeholder="Mandatory reason..."
                              />
                              <div style={{ display: 'flex', gap: 10 }}>
                                <input
                                  type="date"
                                  className="input-field"
                                  value={deferDate}
                                  onChange={(e) => setDeferDate(e.target.value)}
                                />
                                <button
                                  className="btn btn-sm"
                                  onClick={() =>
                                    handleWoAction(
                                      `/api/work-orders/${selectedWo.work_order_id}/defer`,
                                      {
                                        deferred_by: activeUser.name,
                                        deferral_reason: deferReason,
                                        revised_due_date: `${deferDate}T23:59:59+00:00`,
                                        authorizer_role: role,
                                      },
                                      'Work Order deferred (original due preserved)',
                                    )
                                  }
                                >
                                  Defer
                                </button>
                              </div>
                            </div>

                            <div>
                              <label className="field-label">Authorized Cancellation Reason</label>
                              <div style={{ display: 'flex', gap: 10 }}>
                                <input
                                  className="input-field"
                                  style={{ flex: 1 }}
                                  value={cancelReason}
                                  onChange={(e) => setCancelReason(e.target.value)}
                                  placeholder="Mandatory reason..."
                                />
                                <button
                                  className="btn btn-terracotta btn-sm"
                                  onClick={() =>
                                    handleWoAction(
                                      `/api/work-orders/${selectedWo.work_order_id}/cancel`,
                                      {
                                        cancelled_by: activeUser.name,
                                        cancel_reason: cancelReason,
                                        authorizer_role: role,
                                      },
                                      'Authorized cancellation recorded',
                                    )
                                  }
                                >
                                  Cancel Task
                                </button>
                              </div>
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {selectedWo.work_notes && (
                  <div style={{ marginTop: 18, paddingTop: 14, borderTop: '1px dashed var(--stitch-border)' }}>
                    <div className="field-label">Audit Log</div>
                    <pre style={{ fontFamily: 'var(--font-mono)', fontSize: '0.75rem', whiteSpace: 'pre-wrap', color: 'var(--ink-secondary)', margin: 0 }}>
                      {selectedWo.work_notes}
                    </pre>
                  </div>
                )}
              </div>
            )}
          </div>
        </>
      )}

      {/* TAB 3: TELEMETRY & KPIS */}
      {tab === 'Telemetry & KPIs' && (
        <>
          <div className="kpi-grid">
            <div className="kpi-card">
              <div className="metric-label">On-Time Compliance</div>
              <div className="kpi-value">{(kpis?.pm_on_time_compliance_pct ?? 0).toFixed(1)}%</div>
              <div className="kpi-note">{kpis?.counts?.completed_on_time ?? 0} of {kpis?.counts?.scheduled_due ?? 0} due</div>
            </div>
            <div className="kpi-card">
              <div className="metric-label">PM Completion Rate</div>
              <div className="kpi-value">{(kpis?.pm_completion_rate_pct ?? 0).toFixed(1)}%</div>
              <div className="kpi-note">{kpis?.counts?.completed_total ?? 0} of {kpis?.counts?.scheduled_total ?? 0} scheduled</div>
            </div>
            <div className="kpi-card">
              <div className="metric-label">Overdue Task Rate</div>
              <div className="kpi-value">{(kpis?.overdue_task_rate_pct ?? 0).toFixed(1)}%</div>
              <div className="kpi-note">{kpis?.counts?.overdue_open ?? 0} currently overdue</div>
            </div>
            <div className="kpi-card">
              <div className="metric-label">Maintenance Cost</div>
              <div className="kpi-value">₹{Number(kpis?.maintenance_cost_total ?? 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</div>
              <div className="kpi-note">
                Labour ₹{Number(kpis?.labour_cost_total ?? 0).toFixed(0)} · Parts ₹{Number(kpis?.parts_cost_total ?? 0).toFixed(0)}
              </div>
            </div>
            <div className="kpi-card">
              <div className="metric-label">Operating Hours</div>
              <div className="kpi-value">{Number(kpis?.total_operating_hours ?? 0).toFixed(2)} h</div>
              <div className="kpi-note">Across {Object.keys(kpis?.operating_hours_by_station || {}).length} stations</div>
            </div>
          </div>

          <div className="two-col" style={{ marginBottom: 26 }}>
            <SparkChart
              title="Motor Rail Current (INA219)"
              unit="mA"
              data={telemetry}
              valueKey="current_ma"
              color="#243B53"
              threshold={overview?.limits?.max_motor_current_ma ?? 600}
              thresholdLabel="Sustained Limit"
            />
            <SparkChart
              title="Machine Temperature (DS18B20)"
              unit="°C"
              data={telemetry}
              valueKey="temp_c"
              color="#9A3412"
              threshold={overview?.limits?.max_temp_c ?? 60}
              thresholdLabel="Trip Limit"
            />
          </div>

          <div className="two-col">
            <SparkChart
              title="Mechanical Vibration (MPU6050)"
              unit="g"
              data={telemetry}
              valueKey="accel_rms_g"
              color="#166534"
            />
            <div className="card" style={{ display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
              <div>
                <h3 className="section-heading">Compliance CSV Exports</h3>
                <p className="section-sub">Download audit-ready snapshots directly from SQLite.</p>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
                <a className="btn btn-soft" href="/api/export/kpis" download>KPI Summary CSV</a>
                <a className="btn btn-soft" href="/api/export/work_orders" download>Work Orders CSV</a>
                <a className="btn btn-soft" href="/api/export/history" download>Audit History CSV</a>
                <a className="btn btn-soft" href="/api/export/costs" download>Cost Records CSV</a>
              </div>
            </div>
          </div>
        </>
      )}

      {/* TAB 4: MACHINES & AUDIT */}
      {tab === 'Machines & Audit' && (
        <>
          <div className="card" style={{ marginBottom: 26 }}>
            <h3 className="section-heading">Verified Maintenance Audit History</h3>
            <p className="section-sub">Immutable log recorded only upon Supervisor sign-off.</p>
            {assets.history.length === 0 ? (
              <div style={{ color: 'var(--ink-muted)', fontSize: '0.88rem' }}>No verified completions yet.</div>
            ) : (
              <div className="table-wrap">
                <table className="atelier-table">
                  <thead>
                    <tr>
                      <th>Machine</th>
                      <th>Work Order</th>
                      <th>Completed At</th>
                      <th>Runtime</th>
                      <th>Work Done</th>
                      <th>Verified By</th>
                      <th>On Time</th>
                      <th>Cost (₹)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {assets.history.map((h) => (
                      <tr key={h.history_id}>
                        <td>{h.machine_id}</td>
                        <td style={{ fontFamily: 'var(--font-mono)' }}>{h.work_order_id}</td>
                        <td>{new Date(h.completed_at).toLocaleString()}</td>
                        <td style={{ fontFamily: 'var(--font-mono)' }}>{Number(h.runtime_at_service).toFixed(3)} h</td>
                        <td>{h.work_done}</td>
                        <td>{h.verified_by}</td>
                        <td>{h.was_on_time ? 'Yes' : 'Late'}</td>
                        <td style={{ fontFamily: 'var(--font-mono)' }}>₹{Number(h.total_cost_inr ?? 0).toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="two-col" style={{ marginBottom: 26 }}>
            <div className="card">
              <h3 className="section-heading">Machines</h3>
              <div className="table-wrap">
                <table className="atelier-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Name</th>
                      <th>Department</th>
                      <th>Active</th>
                    </tr>
                  </thead>
                  <tbody>
                    {assets.machines.map((m) => (
                      <tr key={m.machine_id}>
                        <td style={{ fontFamily: 'var(--font-mono)' }}>{m.machine_id}</td>
                        <td>{m.name}</td>
                        <td>{m.department}</td>
                        <td>{m.active_flag ? 'Yes' : 'No'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="card">
              <h3 className="section-heading">Maintenance Plans</h3>
              <div className="table-wrap">
                <table className="atelier-table">
                  <thead>
                    <tr>
                      <th>Plan</th>
                      <th>Machine</th>
                      <th>Activity</th>
                      <th>Interval</th>
                    </tr>
                  </thead>
                  <tbody>
                    {assets.plans.map((p) => (
                      <tr key={p.plan_id}>
                        <td style={{ fontFamily: 'var(--font-mono)' }}>{p.plan_id}</td>
                        <td>{p.machine_id}</td>
                        <td>{p.activity}</td>
                        <td style={{ fontFamily: 'var(--font-mono)' }}>
                          {[p.hour_interval ? `${p.hour_interval}h` : null, p.day_interval ? `${p.day_interval}d` : null]
                            .filter(Boolean)
                            .join(' / ')}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          {isSupervisor && (
            <div className="two-col">
              <form className="card form-grid" onSubmit={handleAddMachine}>
                <h3 className="section-heading">Register New Machine</h3>
                <div className="form-row-2">
                  <div>
                    <label className="field-label">Machine ID</label>
                    <input
                      className="input-field"
                      style={{ width: '100%' }}
                      placeholder="ST-04"
                      value={newMachine.machine_id}
                      onChange={(e) => setNewMachine({ ...newMachine, machine_id: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="field-label">Machine Name</label>
                    <input
                      className="input-field"
                      style={{ width: '100%' }}
                      placeholder="Buttonhole Machine"
                      value={newMachine.name}
                      onChange={(e) => setNewMachine({ ...newMachine, name: e.target.value })}
                    />
                  </div>
                </div>
                <div className="form-row-2">
                  <div>
                    <label className="field-label">Department</label>
                    <input
                      className="input-field"
                      style={{ width: '100%' }}
                      value={newMachine.department}
                      onChange={(e) => setNewMachine({ ...newMachine, department: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="field-label">Location</label>
                    <input
                      className="input-field"
                      style={{ width: '100%' }}
                      value={newMachine.location}
                      onChange={(e) => setNewMachine({ ...newMachine, location: e.target.value })}
                    />
                  </div>
                </div>
                <button className="btn btn-primary" type="submit">Add Machine</button>
              </form>

              <form className="card form-grid" onSubmit={handleAddPlan}>
                <h3 className="section-heading">Add Maintenance Plan</h3>
                <div className="form-row-2">
                  <div>
                    <label className="field-label">Plan ID</label>
                    <input
                      className="input-field"
                      style={{ width: '100%' }}
                      placeholder="PL-04"
                      value={newPlan.plan_id}
                      onChange={(e) => setNewPlan({ ...newPlan, plan_id: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="field-label">Machine</label>
                    <select
                      className="select-pill"
                      style={{ width: '100%' }}
                      value={newPlan.machine_id}
                      onChange={(e) => setNewPlan({ ...newPlan, machine_id: e.target.value })}
                    >
                      {assets.machines.map((m) => (
                        <option key={m.machine_id} value={m.machine_id}>{m.machine_id}</option>
                      ))}
                    </select>
                  </div>
                </div>
                <div>
                  <label className="field-label">Activity</label>
                  <input
                    className="input-field"
                    style={{ width: '100%' }}
                    placeholder="Needle Bar & Feed Lubrication"
                    value={newPlan.activity}
                    onChange={(e) => setNewPlan({ ...newPlan, activity: e.target.value })}
                  />
                </div>
                <div className="form-row-2">
                  <div>
                    <label className="field-label">Hour Interval</label>
                    <input
                      type="number"
                      step="0.5"
                      className="input-field"
                      style={{ width: '100%' }}
                      value={newPlan.hour_interval}
                      onChange={(e) => setNewPlan({ ...newPlan, hour_interval: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="field-label">Day Interval (0 = none)</label>
                    <input
                      type="number"
                      step="1"
                      className="input-field"
                      style={{ width: '100%' }}
                      value={newPlan.day_interval}
                      onChange={(e) => setNewPlan({ ...newPlan, day_interval: e.target.value })}
                    />
                  </div>
                </div>
                <button className="btn btn-primary" type="submit">Save Plan</button>
              </form>
            </div>
          )}

          <div className="two-col" style={{ marginTop: 26 }}>
            <div className="card">
              <h3 className="section-heading">RFID Card Registry</h3>
              <p className="section-sub">Registered MFRC522 tags mapped to All Stations or a single station.</p>
              <div className="table-wrap">
                <table className="atelier-table">
                  <thead>
                    <tr>
                      <th>Tag UID</th>
                      <th>Target</th>
                      <th>Label</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rfidTags.map((t) => (
                      <tr key={t.tag_uid}>
                        <td style={{ fontFamily: 'var(--font-mono)' }}>{t.tag_uid}</td>
                        <td><span className="mode-tag">{t.target}</span></td>
                        <td>{t.label}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <form className="card form-grid" onSubmit={handleRegisterRfidTag}>
              <h3 className="section-heading">Register RFID Card</h3>
              <p className="section-sub">Tap an unknown card to read its UID, then assign it here.</p>
              <div className="form-row-2">
                <div>
                  <label className="field-label">Card UID (Hex)</label>
                  <input
                    className="input-field"
                    style={{ width: '100%' }}
                    placeholder="E1:E9:16:06"
                    value={newRfidTag.tag_uid}
                    onChange={(e) => setNewRfidTag({ ...newRfidTag, tag_uid: e.target.value })}
                  />
                </div>
                <div>
                  <label className="field-label">Target Scope</label>
                  <select
                    className="select-pill"
                    style={{ width: '100%' }}
                    value={newRfidTag.target}
                    onChange={(e) => setNewRfidTag({ ...newRfidTag, target: e.target.value })}
                  >
                    <option value="ALL">ALL (All Machines Overview)</option>
                    <option value="ST-01">ST-01 (Lockstitch)</option>
                    <option value="ST-02">ST-02 (Overlock)</option>
                    <option value="ST-03">ST-03 (Cutting)</option>
                  </select>
                </div>
              </div>
              <div>
                <label className="field-label">Card Label</label>
                <input
                  className="input-field"
                  style={{ width: '100%' }}
                  placeholder="Floor Supervisor Keycard"
                  value={newRfidTag.label}
                  onChange={(e) => setNewRfidTag({ ...newRfidTag, label: e.target.value })}
                />
              </div>
              <button className="btn btn-primary" type="submit">Register RFID Tag</button>
            </form>
          </div>
        </>
      )}

      {/* RFID Tap Overview Modal */}
      {rfidModalOpen && rfidLatest?.scan && (
        <div className="rfid-modal-backdrop" onClick={() => setRfidModalOpen(false)}>
          <div className="rfid-modal" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'space-between', alignItems: 'flex-start', gap: 14 }}>
              <div>
                <div className="masthead-eyebrow">
                  RFID Card Tap · {rfidLatest.scan.tag_uid}
                </div>
                <h2 className="section-heading" style={{ fontSize: '1.75rem', marginBottom: 4 }}>
                  {rfidLatest.scan.target === 'ALL'
                    ? 'All Machines Overview'
                    : rfidLatest.scan.target === 'UNKNOWN'
                    ? 'Unregistered RFID Tag'
                    : `${rfidLatest.scan.target} · Machine Snapshot`}
                </h2>
                <div style={{ fontSize: '0.84rem', color: 'var(--ink-secondary)' }}>
                  {rfidLatest.scan.label} · Scanned at {new Date(rfidLatest.scan.timestamp).toLocaleString()}
                </div>
              </div>
              <button className="btn btn-soft btn-sm" onClick={() => setRfidModalOpen(false)}>
                Close
              </button>
            </div>

            {rfidLatest.scan.target === 'UNKNOWN' ? (
              <div className="banner banner-warn" style={{ marginTop: 20, marginBottom: 0 }}>
                <div>
                  Tag <strong>{rfidLatest.scan.tag_uid}</strong> is not registered yet. Copy this UID into the{' '}
                  <strong>Machines &amp; Audit → Register RFID Card</strong> form to map it.
                </div>
                <button
                  className="btn btn-primary btn-sm"
                  onClick={() => {
                    setNewRfidTag({ ...newRfidTag, tag_uid: rfidLatest.scan.tag_uid })
                    setTab('Machines & Audit')
                    setRfidModalOpen(false)
                  }}
                >
                  Register This Tag
                </button>
              </div>
            ) : (
              <div
                className="rfid-modal-grid"
                style={
                  rfidLatest.stations.length === 1
                    ? { gridTemplateColumns: 'minmax(0, 1fr)', maxWidth: 540 }
                    : undefined
                }
              >
                {rfidLatest.stations.map((st) => {
                  const ledKey = `${st.led_r},${st.led_g},${st.led_b}`
                  const badge = LED_BADGES[ledKey] || LED_BADGES['0,1,0']
                  return (
                    <div
                      key={st.station_id}
                      className="card"
                      style={{ padding: '20px 22px', borderTop: `4px solid ${badge.dot}` }}
                    >
                      <div className="station-head" style={{ marginBottom: 14 }}>
                        <div>
                          <div className="station-id">{st.station_id} · {st.state}</div>
                          <div className="station-name" style={{ fontSize: '1.35rem' }}>{st.name}</div>
                        </div>
                        <span
                          className="pill-status"
                          style={{ color: badge.color, background: badge.bg, borderColor: badge.border }}
                        >
                          <span className="pill-dot" style={{ background: badge.dot }} />
                          {badge.label}
                        </span>
                      </div>

                      <div className="station-metrics" style={{ marginBottom: 12 }}>
                        <div>
                          <div className="metric-label">Runtime Hours</div>
                          <div className="metric-value">{Number(st.runtime_hours).toFixed(3)} h</div>
                        </div>
                        <div>
                          <div className="metric-label">Until Next PM</div>
                          <div className="metric-value">
                            {st.hours_to_next_pm !== null ? `${Number(st.hours_to_next_pm).toFixed(2)} h` : '—'}
                          </div>
                        </div>
                      </div>

                      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 8, marginBottom: 12, fontSize: '0.78rem' }}>
                        <div className="stat-tile" style={{ padding: '8px 10px' }}>
                          <div className="stat-k">Temp</div>
                          <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                            {st.temp_c != null ? `${Number(st.temp_c).toFixed(1)}°C` : '—'}
                          </div>
                        </div>
                        <div className="stat-tile" style={{ padding: '8px 10px' }}>
                          <div className="stat-k">Vib</div>
                          <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                            {st.vibration_rms != null ? `${Number(st.vibration_rms).toFixed(2)}g` : '—'}
                          </div>
                        </div>
                        <div className="stat-tile" style={{ padding: '8px 10px' }}>
                          <div className="stat-k">Current</div>
                          <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 600 }}>
                            {st.current_ma != null ? `${Number(st.current_ma).toFixed(0)}mA` : '—'}
                          </div>
                        </div>
                      </div>

                      <div style={{ fontSize: '0.80rem', color: 'var(--ink-secondary)' }}>
                        <div>Open Work Orders: <strong>{st.open_work_orders}</strong></div>
                        <div>
                          Last Service:{' '}
                          {st.last_maintenance ? new Date(st.last_maintenance).toLocaleString() : 'Not yet verified'}
                        </div>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      )}

      {toast && <div className="toast-bar">{toast}</div>}
    </div>
  )
}
