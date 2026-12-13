import React, { useState } from 'react'

export default function SparkChart({
  title,
  unit,
  data,
  valueKey,
  color = '#243B53',
  threshold,
  thresholdLabel,
}) {
  const [hoverIdx, setHoverIdx] = useState(null)

  const width = 560
  const height = 200
  const padL = 44
  const padR = 18
  const padT = 18
  const padB = 28

  const valid = data
    .map((d, i) => ({ idx: i, val: d[valueKey], ts: d.timestamp }))
    .filter((p) => p.val !== null && p.val !== undefined)

  if (valid.length === 0) {
    return (
      <div className="card">
        <div className="section-heading" style={{ fontSize: '1.25rem' }}>{title}</div>
        <div className="section-sub">Waiting for sensor readings...</div>
      </div>
    )
  }

  const values = valid.map((v) => Number(v.val))
  let minV = Math.min(...values)
  let maxV = Math.max(...values)
  if (threshold !== undefined && threshold !== null) {
    maxV = Math.max(maxV, threshold * 1.05)
    minV = Math.min(minV, 0)
  }
  if (maxV - minV < 1e-3) {
    maxV += 1
    minV = Math.max(0, minV - 0.5)
  }

  const plotW = width - padL - padR
  const plotH = height - padT - padB

  const xOf = (i) =>
    valid.length === 1 ? padL + plotW / 2 : padL + (i / (valid.length - 1)) * plotW
  const yOf = (v) => padT + plotH - ((v - minV) / (maxV - minV)) * plotH

  const points = valid.map((p, i) => `${xOf(i).toFixed(1)},${yOf(Number(p.val)).toFixed(1)}`).join(' ')
  const areaPoints = `${xOf(0).toFixed(1)},${padT + plotH} ${points} ${xOf(valid.length - 1).toFixed(1)},${padT + plotH}`

  const latestVal = values[values.length - 1]
  const activePoint = hoverIdx !== null && valid[hoverIdx] ? valid[hoverIdx] : null

  return (
    <div className="card" style={{ padding: '22px 24px' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 12 }}>
        <div>
          <div className="section-heading" style={{ fontSize: '1.25rem', marginBottom: 2 }}>{title}</div>
          <div style={{ fontSize: '0.78rem', color: 'var(--ink-muted)' }}>
            {activePoint ? new Date(activePoint.ts).toLocaleTimeString() : `${valid.length} recent samples`}
          </div>
        </div>
        <div style={{ fontFamily: 'var(--font-mono)', fontSize: '1.15rem', fontWeight: 600, color }}>
          {Number(activePoint ? activePoint.val : latestVal).toFixed(unit === 'g' ? 3 : 1)} {unit}
        </div>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        style={{ width: '100%', height: 'auto', display: 'block' }}
        onMouseLeave={() => setHoverIdx(null)}
      >
        {[0, 0.5, 1].map((frac) => {
          const y = padT + frac * plotH
          const labelVal = maxV - frac * (maxV - minV)
          return (
            <g key={frac}>
              <line x1={padL} y1={y} x2={width - padR} y2={y} stroke="#ECE5DA" strokeDasharray="3 3" />
              <text x={padL - 8} y={y + 4} textAnchor="end" fontSize="10" fill="#847A6E" fontFamily="JetBrains Mono, monospace">
                {labelVal.toFixed(unit === 'g' ? 2 : 0)}
              </text>
            </g>
          )
        })}

        {threshold !== undefined && threshold !== null && (
          <g>
            <line
              x1={padL}
              y1={yOf(threshold)}
              x2={width - padR}
              y2={yOf(threshold)}
              stroke="#991B1B"
              strokeWidth="1.2"
              strokeDasharray="5 4"
            />
            <text
              x={width - padR}
              y={Math.max(12, yOf(threshold) - 5)}
              textAnchor="end"
              fontSize="10"
              fill="#991B1B"
              fontFamily="DM Sans, sans-serif"
            >
              {thresholdLabel || `Limit ${threshold}`}
            </text>
          </g>
        )}

        <polygon points={areaPoints} fill={color} fillOpacity="0.08" />
        <polyline fill="none" stroke={color} strokeWidth="2.2" strokeLinejoin="round" strokeLinecap="round" points={points} />

        {valid.map((p, i) => (
          <rect
            key={p.idx}
            x={xOf(i) - plotW / Math.max(2, valid.length) / 2}
            y={padT}
            width={plotW / Math.max(1, valid.length)}
            height={plotH}
            fill="transparent"
            onMouseEnter={() => setHoverIdx(i)}
          />
        ))}

        {activePoint && (
          <circle
            cx={xOf(hoverIdx)}
            cy={yOf(Number(activePoint.val))}
            r="4.5"
            fill="#FFFFFF"
            stroke={color}
            strokeWidth="2.5"
          />
        )}
      </svg>
    </div>
  )
}
