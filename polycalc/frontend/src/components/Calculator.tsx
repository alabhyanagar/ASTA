import { FormEvent, useId, useState } from 'react'

interface CalcResult {
  result: number
  operation: string
}

const OPERATIONS = [
  { value: 'add', label: 'Add (+)' },
  { value: 'subtract', label: 'Subtract (-)' },
  { value: 'multiply', label: 'Multiply (×)' },
  { value: 'divide', label: 'Divide (÷)' },
] as const

function extractErrorMessage(data: unknown): string {
  if (!data || typeof data !== 'object') {
    return 'Calculation failed'
  }
  const detail = (data as { detail?: unknown }).detail
  if (typeof detail === 'string' && detail.trim()) {
    return detail
  }
  if (Array.isArray(detail) && detail.length > 0) {
    const messages = detail
      .map((item) =>
        item && typeof item === 'object' && 'msg' in item && typeof item.msg === 'string'
          ? item.msg
          : null
      )
      .filter((msg): msg is string => Boolean(msg))
    if (messages.length > 0) {
      return messages.join('; ')
    }
  }
  return 'Calculation failed'
}

export function Calculator() {
  const [a, setA] = useState('')
  const [b, setB] = useState('')
  const [operation, setOperation] = useState('add')
  const [result, setResult] = useState<CalcResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const baseId = useId()
  const inputAId = `${baseId}-value-a`
  const inputBId = `${baseId}-value-b`
  const operationId = `${baseId}-operation`

  const calculate = async () => {
    const trimmedA = a.trim()
    const trimmedB = b.trim()

    if (!trimmedA || !trimmedB) {
      setError('Both values are required')
      setResult(null)
      return
    }

    const numA = Number(trimmedA)
    const numB = Number(trimmedB)

    if (!Number.isFinite(numA) || !Number.isFinite(numB)) {
      setError('Please enter valid finite numbers')
      setResult(null)
      return
    }

    setLoading(true)
    setError('')

    try {
      const response = await fetch('/calc', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          operation,
          a: numA,
          b: numB,
        }),
      })
      const data: unknown = await response.json().catch(() => null)
      if (!response.ok) {
        setError(extractErrorMessage(data))
        setResult(null)
      } else {
        setResult(data as CalcResult)
      }
    } catch {
      setError('Failed to connect to API')
      setResult(null)
    } finally {
      setLoading(false)
    }
  }

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    void calculate()
  }

  const handleClear = () => {
    setA('')
    setB('')
    setOperation('add')
    setResult(null)
    setError('')
  }

  return (
    <section className="calc-card" aria-labelledby={`${baseId}-heading`}>
      <header className="calc-header">
        <h1 id={`${baseId}-heading`} className="calc-title">
          PolyCalc
        </h1>
        <p className="calc-subtitle">Multi-stack arithmetic calculator</p>
      </header>

      <form className="calc-form" onSubmit={handleSubmit} noValidate>
        <div className="calc-inputs-grid">
          <div className="calc-field">
            <label htmlFor={inputAId} className="calc-label">
              Value A
            </label>
            <input
              id={inputAId}
              name="a"
              type="number"
              step="any"
              value={a}
              onChange={(e) => {
                setA(e.target.value)
                if (error) setError('')
              }}
              placeholder="Value A"
              className="calc-input"
              required
            />
          </div>

          <div className="calc-field">
            <label htmlFor={inputBId} className="calc-label">
              Value B
            </label>
            <input
              id={inputBId}
              name="b"
              type="number"
              step="any"
              value={b}
              onChange={(e) => {
                setB(e.target.value)
                if (error) setError('')
              }}
              placeholder="Value B"
              className="calc-input"
              required
            />
          </div>
        </div>

        <div className="calc-field">
          <label htmlFor={operationId} className="calc-label">
            Operation
          </label>
          <select
            id={operationId}
            name="operation"
            value={operation}
            onChange={(e) => setOperation(e.target.value)}
            className="calc-select"
          >
            {OPERATIONS.map((op) => (
              <option key={op.value} value={op.value}>
                {op.label}
              </option>
            ))}
          </select>
        </div>

        <div className="calc-actions">
          <button
            type="submit"
            disabled={loading}
            className="calc-button calc-button--primary"
          >
            {loading ? 'Calculating...' : 'Calculate'}
          </button>
          <button
            type="button"
            onClick={handleClear}
            disabled={loading}
            className="calc-button calc-button--secondary"
          >
            Clear
          </button>
        </div>
      </form>

      {error && (
        <div role="alert" className="calc-error">
          <strong>Error:</strong> {error}
        </div>
      )}

      {result && (
        <div role="status" aria-live="polite" className="calc-result">
          <strong>Result: {result.result}</strong> ({result.operation})
        </div>
      )}
    </section>
  )
}
