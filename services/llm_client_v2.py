from __future__ import annotations

import functools
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence, TypeVar

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)
from pydantic import BaseModel, ValidationError




def print_log(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        print(f"Выполняется функция '{func.__name__}'...")
        result = func(*args, **kwargs)
        print(f"Функция '{func.__name__}' завершена.")
        return result
    return wrapper

logger = logging.getLogger(__name__)

ModelT = TypeVar("ModelT", bound=BaseModel)
SystemPrompt = str | Sequence[Mapping[str, Any]]
UserContent = str | Mapping[str, Any] | Sequence[Any]


class LLMClientError(RuntimeError):
    """Базовая ошибка, обнаруженная самим LLMClient."""


class LLMResponseError(LLMClientError):
    """API ответил, но полученный ответ нельзя безопасно использовать."""


class LLMJSONError(LLMClientError):
    """Ответ модели не является валидным JSON или не прошёл проверку схемы."""


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """
    Результат обычного запроса к модели.

    Поля:
        text: текст ответа модели;
        model: модель, указанная сервером в ответе;
        finish_reason: причина завершения генерации;
        request_id: идентификатор запроса на стороне API;
        prompt_tokens: количество входных токенов;
        completion_tokens: количество выходных токенов;
        total_tokens: общее количество токенов.

    Значения token-полей могут быть None, если OpenAI-compatible сервер
    не возвращает объект usage.
    """

    text: str
    model: str
    finish_reason: str | None
    request_id: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None


@dataclass(frozen=True, slots=True)
class LLMJSONResponse:
    """
    Результат запроса, от которого ожидался JSON.

    Поля:
        data:
            Pydantic-объект, если передан response_model, иначе обычный
            Python-объект, полученный через json.loads.

        response:
            Исходный ответ модели с текстом, request_id и usage.
    """

    data: Any
    response: LLMResponse


class LLMClient:
    """
    Простой stateless-клиент для OpenAI и OpenAI-compatible API.

    Клиент не хранит историю диалога и не управляет CHAT_MEMORY. Контекст,
    chunk_id, HTML, target_code и другие данные передаются явно в каждом
    запросе. Это делает обработку чанков воспроизводимой и позволяет безопасно
    запускать запросы параллельно.

    Доступны два основных метода:

    - complete() — получить обычный текст;
    - complete_json() — получить JSON и при необходимости проверить его
      через Pydantic-модель.

    Параметры конструктора:
        api_key:
            API-ключ. Если не передан, читается OPENAI_API_KEY.

        model:
            Модель по умолчанию. Если не передана, читается DEFAULT_MODEL,
            затем используется qwen3.6-35b.

        base_url:
            OpenAI-compatible endpoint. Если не передан, читается
            BASE_OPENAI_URL, затем OPENAI_BASE_URL. Если адрес отсутствует,
            SDK использует стандартный endpoint OpenAI.

        timeout:
            Тайм-аут запроса в секундах.

        max_retries:
            Количество автоматических повторов OpenAI SDK. Дополнительного
            ручного retry-цикла в клиенте нет.

        supports_json_mode:
            Нужно ли использовать response_format={"type": "json_object"}
            в complete_json(). Установите False, если ваш endpoint не
            поддерживает этот параметр.

        default_extra_body:
            Provider-specific параметры, которые передаются во все запросы.
            Например, сюда можно поместить настройки отключения thinking
            для Qwen.
    """

    JSON_INSTRUCTION = (
        "Верни только один валидный JSON-объект. "
        "Не используй Markdown и не добавляй текст до или после JSON."
    )

    CODE_FENCE_PATTERN = re.compile(
        r"^\s*```(?:json)?\s*(.*?)\s*```\s*$",
        flags=re.IGNORECASE | re.DOTALL,
    )

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 120.0,
        max_retries: int = 2,
        supports_json_mode: bool = True,
        default_extra_body: Mapping[str, Any] | None = None,
    ) -> None:
        """
        Создаёт экземпляр клиента и проверяет его базовые настройки.

        Проверка ключа выполняется здесь, а не при импорте модуля. Поэтому
        файл можно импортировать в Django, тестах и management-командах,
        которые не создают LLMClient.

        Raises:
            ValueError: если отсутствует API-ключ, имя модели пустое,
            timeout не положительный или max_retries отрицательный.
        """
        resolved_api_key = api_key or os.getenv("OPENAI_API_KEY")
        resolved_model = model or os.getenv("DEFAULT_MODEL", "qwen3.6-35b")
        resolved_base_url = (
            base_url
            or os.getenv("BASE_OPENAI_URL")
            or os.getenv("OPENAI_BASE_URL")
        )

        if not resolved_api_key:
            raise ValueError(
                "Не задан API-ключ. Передайте api_key или установите "
                "OPENAI_API_KEY."
            )
        if not resolved_model.strip():
            raise ValueError("Имя модели не может быть пустым.")
        if timeout <= 0:
            raise ValueError("timeout должен быть больше нуля.")
        if max_retries < 0:
            raise ValueError("max_retries не может быть отрицательным.")

        client_params: dict[str, Any] = {
            "api_key": resolved_api_key,
            "timeout": timeout,
            "max_retries": max_retries,
        }
        if resolved_base_url:
            client_params["base_url"] = resolved_base_url

        self.model = resolved_model
        self.supports_json_mode = supports_json_mode
        self.default_extra_body = dict(default_extra_body or {})
        self.client = OpenAI(**client_params)

        logger.info(
            "LLMClient initialized: model=%s, json_mode=%s",
            self.model,
            self.supports_json_mode,
        )

    def complete(
        self,
        *,
        system_prompt: SystemPrompt,
        user_content: UserContent,
        model: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int = 3_000,
        timeout: float | None = None,
        extra_body: Mapping[str, Any] | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        """
        Отправляет один запрос и возвращает текст с метаданными.

        system_prompt может быть строкой или списком готовых сообщений:

            [
                {"role": "system", "content": "Общая роль"},
                {"role": "system", "content": "Конкретная задача"},
            ]

        user_content может быть строкой, словарём или списком. Словарь и список
        сериализуются через json.dumps(ensure_ascii=False), поэтому данные
        можно передавать структурированно, без ручной сборки XML-подобных
        блоков через f-string.

        Параметры:
            model: модель текущего запроса или модель клиента;
            temperature: температура генерации;
            max_output_tokens: лимит выходных токенов;
            timeout: тайм-аут только текущего запроса;
            extra_body: provider-specific параметры текущего запроса;
            json_mode: добавить response_format=json_object.

        Returns:
            LLMResponse с текстом, request_id, finish_reason и usage.

        Raises:
            ValueError: при некорректных параметрах;
            LLMResponseError: при пустом или обрезанном ответе;
            исключения OpenAI SDK: после исчерпания retries SDK.
        """
        if not 0.0 <= temperature <= 2.0:
            raise ValueError("temperature должна быть в диапазоне 0.0–2.0.")
        if max_output_tokens <= 0:
            raise ValueError("max_output_tokens должен быть больше нуля.")
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout должен быть больше нуля.")

        messages = self._build_messages(
            system_prompt=system_prompt,
            user_content=user_content,
        )

        merged_extra_body = {
            **self.default_extra_body,
            **dict(extra_body or {}),
        }

        request_params: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "temperature": temperature,
            "max_completion_tokens": max_output_tokens,
        }
        if merged_extra_body:
            request_params["extra_body"] = merged_extra_body
        if json_mode:
            request_params["response_format"] = {"type": "json_object"}

        request_client = (
            self.client.with_options(timeout=timeout)
            if timeout is not None
            else self.client
        )

        try:
            completion = request_client.chat.completions.create(**request_params)
        except RateLimitError as error:
            logger.error(
                "LLM rate limit: request_id=%s",
                getattr(error, "request_id", None),
            )
            raise
        except APITimeoutError:
            logger.error("LLM request timed out")
            raise
        except APIConnectionError as error:
            logger.error("LLM connection error: %s", error)
            raise
        except APIStatusError as error:
            logger.error(
                "LLM API error: status=%s request_id=%s",
                error.status_code,
                getattr(error, "request_id", None),
            )
            raise

        if not completion.choices:
            raise LLMResponseError("API вернул ответ без choices.")

        choice = completion.choices[0]
        if choice.finish_reason == "length":
            raise LLMResponseError(
                "Ответ обрезан по лимиту токенов. Увеличьте "
                "max_output_tokens или уменьшите входной контекст."
            )

        text = choice.message.content
        if not isinstance(text, str) or not text.strip():
            raise LLMResponseError("Модель вернула пустой текстовый ответ.")

        usage = completion.usage
        return LLMResponse(
            text=text,
            model=completion.model or (model or self.model),
            finish_reason=choice.finish_reason,
            request_id=getattr(completion, "_request_id", None),
            prompt_tokens=(
                getattr(usage, "prompt_tokens", None) if usage else None
            ),
            completion_tokens=(
                getattr(usage, "completion_tokens", None) if usage else None
            ),
            total_tokens=(
                getattr(usage, "total_tokens", None) if usage else None
            ),
        )

    def complete_json(
        self,
        *,
        system_prompt: SystemPrompt,
        user_content: UserContent,
        response_model: type[ModelT] | None = None,
        model: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int = 3_000,
        timeout: float | None = None,
        extra_body: Mapping[str, Any] | None = None,
        use_json_mode: bool | None = None,
    ) -> LLMJSONResponse:
        """
        Получает JSON и проверяет его структуру.

        Проверка выполняется последовательно:

        1. complete() проверяет, что ответ не пустой и не обрезан;
        2. внешняя обёртка ```json удаляется, если модель её добавила;
        3. json.loads проверяет синтаксис JSON;
        4. response_model.model_validate проверяет схему, если передана
           Pydantic-модель.

        use_json_mode определяет, отправлять ли response_format=json_object.
        При None используется supports_json_mode клиента. Если сторонний
        endpoint возвращает 400 на response_format, задайте
        supports_json_mode=False при создании клиента.

        Returns:
            LLMJSONResponse. В data находится Pydantic-объект или обычный
            результат json.loads. В response находится исходный LLMResponse.

        Raises:
            LLMJSONError: при невалидном JSON или ошибке Pydantic;
            TypeError: если response_model не наследуется от BaseModel;
            ошибки complete(): при проблеме API или небезопасном ответе.
        """
        json_prompt = self._append_json_instruction(system_prompt)
        resolved_json_mode = (
            self.supports_json_mode
            if use_json_mode is None
            else use_json_mode
        )

        response = self.complete(
            system_prompt=json_prompt,
            user_content=user_content,
            model=model,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            timeout=timeout,
            extra_body=extra_body,
            json_mode=resolved_json_mode,
        )

        cleaned_text = self._strip_code_fence(response.text)
        try:
            parsed_data = json.loads(cleaned_text)
        except json.JSONDecodeError as error:
            raise LLMJSONError(
                "Модель вернула невалидный JSON: "
                f"строка {error.lineno}, столбец {error.colno}."
            ) from error

        if response_model is None:
            validated_data = parsed_data
        else:
            if not isinstance(response_model, type) or not issubclass(
                response_model,
                BaseModel,
            ):
                raise TypeError(
                    "response_model должен наследоваться от pydantic.BaseModel."
                )
            try:
                validated_data = response_model.model_validate(parsed_data)
            except ValidationError as error:
                raise LLMJSONError(
                    "JSON не соответствует Pydantic-схеме. "
                    f"Ошибок: {error.error_count()}. "
                    f"Детали: {error.errors(include_input=False)}"
                ) from error

        return LLMJSONResponse(
            data=validated_data,
            response=response,
        )

    @staticmethod
    def _build_messages(
        *,
        system_prompt: SystemPrompt,
        user_content: UserContent,
    ) -> list[dict[str, Any]]:
        """
        Создаёт новый список сообщений для Chat Completions API.

        Исходный список system_prompt не изменяется. Каждое системное
        сообщение должно содержать непустые role и content.

        user_content:
        - строка передаётся без изменения;
        - словарь или список сериализуется в компактный JSON.

        Raises:
            ValueError: если prompt или user_content пусты;
            TypeError: если передан неподдерживаемый тип.
        """
        if isinstance(system_prompt, str):
            if not system_prompt.strip():
                raise ValueError("system_prompt не может быть пустым.")
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": system_prompt}
            ]
        elif isinstance(system_prompt, Sequence):
            if not system_prompt:
                raise ValueError("Список system_prompt не может быть пустым.")
            messages = []
            for index, message in enumerate(system_prompt):
                if not isinstance(message, Mapping):
                    raise TypeError(
                        f"system_prompt[{index}] должен быть словарём."
                    )
                role = message.get("role")
                content = message.get("content")
                if not isinstance(role, str) or not role:
                    raise ValueError(
                        f"system_prompt[{index}] содержит некорректный role."
                    )
                if not isinstance(content, str) or not content.strip():
                    raise ValueError(
                        f"system_prompt[{index}] содержит пустой content."
                    )
                messages.append(dict(message))
        else:
            raise TypeError(
                "system_prompt должен быть строкой или списком сообщений."
            )

        if isinstance(user_content, str):
            if not user_content.strip():
                raise ValueError("user_content не может быть пустым.")
            serialized_content = user_content
        elif isinstance(user_content, Mapping) or (
            isinstance(user_content, Sequence)
            and not isinstance(user_content, (str, bytes, bytearray))
        ):
            serialized_content = json.dumps(
                user_content,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        else:
            raise TypeError(
                "user_content должен быть строкой, словарём или списком."
            )

        messages.append({"role": "user", "content": serialized_content})
        return messages

    @classmethod
    def _append_json_instruction(
        cls,
        system_prompt: SystemPrompt,
    ) -> list[dict[str, Any]]:
        """
        Возвращает копию системного prompt с дополнительным требованием JSON.

        Метод не изменяет исходный prompt. Дополнительная инструкция нужна,
        потому что некоторые реализации JSON mode требуют явного упоминания
        JSON в сообщениях запроса.
        """
        if isinstance(system_prompt, str):
            messages = [{"role": "system", "content": system_prompt}]
        else:
            messages = [dict(message) for message in system_prompt]

        messages.append(
            {"role": "system", "content": cls.JSON_INSTRUCTION}
        )
        return messages

    @classmethod
    def _strip_code_fence(cls, text: str) -> str:
        """
        Удаляет только Markdown-обёртку, окружающую весь JSON-ответ.

        Метод намеренно не пытается исправлять кавычки, запятые или вырезать
        данные между первой и последней фигурной скобкой. Автоматический
        «ремонт» может скрыть ошибку модели и изменить смысл ответа.
        """
        match = cls.CODE_FENCE_PATTERN.match(text)
        return match.group(1).strip() if match else text.strip()

    def close(self) -> None:
        """
        Закрывает HTTP-соединения OpenAI SDK.

        Метод полезен в короткоживущих скриптах, Django management-командах
        и тестах. После close() этот экземпляр использовать не следует.
        """
        self.client.close()
