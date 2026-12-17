from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from typing import Literal

import torch
from fastapi import FastAPI, HTTPException
from peft import PeftModel
from pydantic import BaseModel, Field
from transformers import AutoModelForCausalLM, AutoTokenizer


MODEL_ID = "llama3_cot_v2"
BASE_MODEL = os.getenv(
    "MAP_AGENT_BASE_MODEL",
    "/root/autodl-tmp/llama3_model/LLM-Research/Meta-Llama-3-8B-Instruct",
)
ADAPTER = os.getenv(
    "MAP_AGENT_ADAPTER",
    "/root/autodl-tmp/LLaMA-Factory/saves/Llama-3-8B-Instruct/lora/llama3_cot_v2",
)
MAX_NEW_TOKENS = 768
MAX_QUEUE_WAIT_SECONDS = 10.0
logger = logging.getLogger("uvicorn.error")


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    model: str = MODEL_ID
    messages: list[Message] = Field(min_length=1)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=384, ge=1)
    stream: bool = False


class ModelRuntime:
    def __init__(self) -> None:
        self.tokenizer = None
        self.model = None
        self.eos_ids: set[int] = set()
        self.ready = False
        self.waiting_slots = threading.BoundedSemaphore(3)
        self.generation = threading.Lock()

    def load_and_warm(self) -> None:
        started = time.perf_counter()
        if not torch.cuda.is_available():
            raise RuntimeError("A CUDA GPU is required")
        if not torch.cuda.is_bf16_supported():
            raise RuntimeError("A BF16-capable CUDA GPU is required")
        logger.info("Loading %s in BF16 on CUDA", MODEL_ID)
        self.tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL, local_files_only=True)
        base = AutoModelForCausalLM.from_pretrained(
            BASE_MODEL, local_files_only=True, dtype=torch.bfloat16, device_map={"": 0}
        )
        with torch.no_grad():
            self.model = PeftModel.from_pretrained(base, ADAPTER, is_trainable=False).merge_and_unload()
        self.model.eval()
        self.eos_ids = {self.tokenizer.eos_token_id}
        if "<|eot_id|>" in self.tokenizer.get_vocab():
            self.eos_ids.add(self.tokenizer.convert_tokens_to_ids("<|eot_id|>"))
        loaded = time.perf_counter()
        self.generate([{"role": "user", "content": "仅回复 OK。"}], 2, 0.0)
        self.ready = True
        logger.info(
            "Ready model=%s load_seconds=%.2f warmup_seconds=%.2f",
            MODEL_ID, loaded - started, time.perf_counter() - loaded,
        )

    @torch.inference_mode()
    def generate(self, messages: list[dict[str, str]], max_tokens: int, temperature: float):
        try:
            inputs = self.tokenizer.apply_chat_template(
                messages, add_generation_prompt=True, tokenize=True, return_tensors="pt", return_dict=True
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid chat message sequence.") from exc
        prompt_tokens = inputs["input_ids"].shape[-1]
        context_limit = self.model.config.max_position_embeddings
        if prompt_tokens + max_tokens > context_limit:
            raise HTTPException(status_code=400, detail=f"Prompt and completion exceed {context_limit} tokens.")
        inputs = inputs.to(self.model.device)
        sample = temperature > 0
        output = self.model.generate(
            **inputs,
            max_new_tokens=max_tokens,
            do_sample=sample,
            temperature=temperature if sample else None,
            top_p=1.0 if sample else None,
            top_k=0 if sample else None,
            eos_token_id=sorted(self.eos_ids),
            pad_token_id=self.tokenizer.eos_token_id,
            use_cache=True,
        )
        completion = output[0, prompt_tokens:].tolist()
        reason = "stop" if not completion or completion[-1] in self.eos_ids else "length"
        return self.tokenizer.decode(completion, skip_special_tokens=True), prompt_tokens, len(completion), reason


runtime = ModelRuntime()


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(asyncio.to_thread(runtime.load_and_warm))

    def log_load_errors(completed: asyncio.Task) -> None:
        if not completed.cancelled() and (error := completed.exception()) is not None:
            logger.error("Model loading failed", exc_info=error)

    task.add_done_callback(log_load_errors)
    try:
        yield
    finally:
        if not task.done():
            task.cancel()


app = FastAPI(title="MapAgent Model Service", lifespan=lifespan)


@app.get("/health")
def health():
    return {"ready": runtime.ready, "model": MODEL_ID}


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "created": 0, "owned_by": "mapagent"}]}


@app.post("/v1/chat/completions")
def chat(request: ChatRequest):
    if request.model != MODEL_ID:
        raise HTTPException(status_code=404, detail=f"Model {request.model} is unavailable.")
    if request.stream:
        raise HTTPException(status_code=400, detail="Use stream=false for this endpoint.")
    if not runtime.ready:
        raise HTTPException(status_code=503, detail="The model is warming up.")
    if not runtime.waiting_slots.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="The generation queue is full.")

    request_id = f"chatcmpl-{uuid.uuid4().hex}"
    entered = time.perf_counter()
    try:
        if not runtime.generation.acquire(timeout=MAX_QUEUE_WAIT_SECONDS):
            raise HTTPException(status_code=429, detail="Timed out waiting for the generation queue.")
        try:
            started = time.perf_counter()
            content, prompt_tokens, completion_tokens, reason = runtime.generate(
                [message.model_dump() for message in request.messages],
                min(request.max_tokens, MAX_NEW_TOKENS), request.temperature,
            )
        finally:
            runtime.generation.release()
    finally:
        runtime.waiting_slots.release()

    logger.info(
        "Generation id=%s prompt_tokens=%d output_tokens=%d queue_seconds=%.2f elapsed_seconds=%.2f finish=%s",
        request_id, prompt_tokens, completion_tokens, started - entered, time.perf_counter() - started, reason,
    )
    return {
        "id": request_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": MODEL_ID,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": reason}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8008, workers=1)
