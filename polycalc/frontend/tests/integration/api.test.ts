import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { Calculator } from '../../src/components/Calculator'

global.fetch = vi.fn()

beforeEach(() => {
  vi.resetAllMocks()
})

describe('Calculator', () => {
  beforeEach(() => {
    vi.mocked(fetch).mockResolvedValue({
      ok: true,
      json: async () => ({ result: 5, operation: 'add' })
    } as Response)
  })

  it('renders calculator form', () => {
    render(<Calculator />)
    expect(screen.getByPlaceholderText('Value A')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('Value B')).toBeInTheDocument()
    expect(screen.getByRole('combobox')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /calculate/i })).toBeInTheDocument()
  })

  it('performs calculation and shows result', async () => {
    render(<Calculator />)

    fireEvent.change(screen.getByPlaceholderText('Value A'), { target: { value: '2' } })
    fireEvent.change(screen.getByPlaceholderText('Value B'), { target: { value: '3' } })
    fireEvent.click(screen.getByRole('button', { name: /calculate/i }))

    await waitFor(() => {
      expect(screen.getByText(/Result:/)).toBeInTheDocument()
    })
    expect(screen.getByText(/Result: 5/)).toBeInTheDocument()
  })

  it('shows error on API failure', async () => {
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: false,
      status: 400,
      json: async () => ({ detail: 'Division by zero' })
    } as Response)

    render(<Calculator />)
    fireEvent.change(screen.getByPlaceholderText('Value A'), { target: { value: '10' } })
    fireEvent.change(screen.getByPlaceholderText('Value B'), { target: { value: '0' } })
    fireEvent.click(screen.getByRole('button', { name: /calculate/i }))

    await waitFor(() => {
      expect(screen.getByText(/Division by zero/)).toBeInTheDocument()
    })
  })
})
})