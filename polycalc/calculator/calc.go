package calculator

import (
	"errors"
	"fmt"
)

type Operation string

const (
	Add      Operation = "add"
	Subtract Operation = "subtract"
	Multiply Operation = "multiply"
	Divide   Operation = "divide"
)

type Request struct {
	Operation Operation
	A         float64
	B         float64
}

type Response struct {
	Result     float64
	Operation string
}

func Calculate(req Request) (Response, error) {
	var result float64
	switch req.Operation {
	case Add:
		result = req.A + req.B
	case Subtract:
		result = req.A - req.B
	case Multiply:
		result = req.A * req.B
	case Divide:
		if req.B == 0 {
			return Response{}, errors.New("division by zero")
		}
		result = req.A / req.B
	default:
		return Response{}, fmt.Errorf("unknown operation: %s", req.Operation)
	}
	return Response{Result: result, Operation: string(req.Operation)}, nil
}