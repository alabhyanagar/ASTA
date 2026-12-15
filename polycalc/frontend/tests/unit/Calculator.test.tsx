import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { Calculator } from '../../src/components/Calculator'
import { vi } from 'vitest'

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

  it('handles 422 array validation details without crashing', async () => {
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: false,
      status: 422,
      json: async () => ({
        detail: [{ msg: 'Input should be a valid number' }]
      })
    } as Response)

    render(<Calculator />)
    fireEvent.change(screen.getByPlaceholderText('Value A'), { target: { value: '10' } })
    fireEvent.change(screen.getByPlaceholderText('Value B'), { target: { value: '2' } })
    fireEvent.click(screen.getByRole('button', { name: /calculate/i }))

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Input should be a valid number')
    })
  })

  it('clears inputs, result, and error when clicking Clear', async () => {
    render(<Calculator />)
    const inputA = screen.getByPlaceholderText('Value A') as HTMLInputElement
    const inputB = screen.getByPlaceholderText('Value B') as HTMLInputElement

    fireEvent.change(inputA, { target: { value: '2' } })
    fireEvent.change(inputB, { target: { value: '3' } })
    fireEvent.click(screen.getByRole('button', { name: /calculate/i }))

    await waitFor(() => {
      expect(screen.getByText(/Result: 5/)).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: /clear/i }))
    expect(inputA.value).toBe('')
    expect(inputB.value).toBe('')
    expect(screen.queryByText(/Result:/)).not.toBeInTheDocument()
  })
})