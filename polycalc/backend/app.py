import math

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

app = FastAPI(title="PolyCalc API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class CalcRequest(BaseModel):
    operation: str  # add, subtract, multiply, divide
    a: float
    b: float


class CalcResponse(BaseModel):
    result: float
    operation: str


@app.get("/health")
async def health():
    return {"status": "healthy", "service": "polycalc-backend"}


@app.post("/calc", response_model=CalcResponse)
async def calculate(req: CalcRequest):
    if not (math.isfinite(req.a) and math.isfinite(req.b)):
        raise HTTPException(400, "Inputs must be finite numbers")

    ops = {
        "add": lambda a, b: a + b,
        "subtract": lambda a, b: a - b,
        "multiply": lambda a, b: a * b,
        "divide": lambda a, b: a / b,
    }
    if req.operation not in ops:
        raise HTTPException(400, f"Unknown operation: {req.operation}")
    if req.operation == "divide" and req.b == 0:
        raise HTTPException(400, "Division by zero")

    result = ops[req.operation](req.a, req.b)
    if not math.isfinite(result):
        raise HTTPException(400, "Calculation result overflowed")
    if result == 0:
        result = 0.0

    return CalcResponse(result=result, operation=req.operation)