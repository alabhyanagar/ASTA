package calculator

import (
	"testing"
)

func TestCalculate_Add(t *testing.T) {
	result, err := Calculate(Request{Operation: Add, A: 2, B: 3})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if result.Result != 5 {
		t.Errorf("expected 5, got %f", result.Result)
	}
}

func TestCalculate_Subtract(t *testing.T) {
	result, err := Calculate(Request{Operation: Subtract, A: 10, B: 4})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if result.Result != 6 {
		t.Errorf("expected 6, got %f", result.Result)
	}
}

func TestCalculate_Multiply(t *testing.T) {
	result, err := Calculate(Request{Operation: Multiply, A: 3, B: 7})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if result.Result != 21 {
		t.Errorf("expected 21, got %f", result.Result)
	}
}

func TestCalculate_Divide(t *testing.T) {
	result, err := Calculate(Request{Operation: Divide, A: 20, B: 4})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if result.Result != 5 {
		t.Errorf("expected 5, got %f", result.Result)
	}
}

func TestCalculate_DivideByZero(t *testing.T) {
	_, err := Calculate(Request{Operation: Divide, A: 10, B: 0})
	if err == nil {
		t.Error("expected error for division by zero")
	}
}

func TestCalculate_InvalidOperation(t *testing.T) {
	_, err := Calculate(Request{Operation: "modulo", A: 10, B: 3})
	if err == nil {
		t.Error("expected error for unknown operation")
	}
}