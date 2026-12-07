import { useState } from 'react'

interface CalcResult {
  result: number
  operation: string
}

export function Calculator() {
  const [a, setA] = useState('')
  const [b, setB] = useState('')
  const [operation, setOperation] = useState('add')
  const [result, setResult] = useState<{ result: number; operation: string } | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const operations = [
    { value: 'add', label: 'Add (+)' },
    { value: 'subtract', label: 'Subtract (-)' },
    { value: 'multiply', label: 'Multiply (×)' },
    { value: 'divide', label: 'Divide (÷)' },
  ]

  const calculate = async () => {
    if (!a || !b) {
      setError('Both values are required')
      return
    }
    setLoading(true)
    setError('')
    try {
      const response = await fetch('http://localhost:8000/calc', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          operation,
          a: parseFloat(a),
          b: parseFloat(b)
        })
      })
      const data = await response.json()
      if (!response.ok) {
        setError(data.detail || 'Calculation failed')
        setResult(null)
      } else {
        setResult(data as { result: number; operation: string })
      }
    } catch (err) {
      setError('Failed to connect to API')
      setResult(null)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div style={{ padding: '20px', maxWidth: '400px', margin: '0 auto' }}>
      <h1>PolyCalc</h1>
      <div style={{ display: 'flex', gap: '10px', marginBottom: '10px' }}>
        <input
          type="number"
          value={a}
          onChange={(e) => setA(e.target.value)}
          placeholder="Value A"
          style={{ flex: 1, padding: '8px' }}
        />
        <input
          type="number"
          value={b}
          onChange={(e) => setB(e.target.value)}
          placeholder="Value B"
          style={{ flex: 1, padding: '8px' }}
        />
      </div>
      <select
        value={operation}
        onChange={(e) => setOperation(e.target.value)}
        style={{ width: '100%', padding: '8px', marginBottom: '10px' }}
      >
        {operations.map((op) => (
          <option key={op.value} value={op.value}>{op.label}</option>
        ))}
      </select>
      <button
        onClick={calculate}
        disabled={loading}
        style={{ width: '100%', padding: '10px', background: '#007bff', color: 'white', border: 'none', borderRadius: '4px' }}
      >
        {loading ? 'Calculating...' : 'Calculate'}
      </button>
      {error && <div style={{ color: 'red', marginTop: '10px' }}>{error}</div>}
      {result && (
        <div style={{ marginTop: '20px', padding: '10px', background: '#f0f0f0', borderRadius: '4px' }}>
          <strong>Result:</strong> {result.result} ({result.operation})
        </div>
      )}
    </div>
  )
}