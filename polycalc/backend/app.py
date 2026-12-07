from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional

app = FastAPI(title="PolyCalc API", version="1.0.0")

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
    ops = {
        "add": lambda a, b: a + b,
        "subtract": lambda a, b: a - b,
        "multiply": lambda a, b: a * b,
        "divide": lambda a, b: a / b if b != 0 else None
    }
    if req.operation not in ops:
        raise HTTPException(400, f"Unknown operation: {req.operation}")
    if req.operation == "divide" and req.b == 0:
        raise HTTPException(400, "Division by zero")
    result = ops[req.operation](req.a, req.b)
    return CalcResponse(result=result, operation=req.operation)