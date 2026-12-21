import re

# Names that a sentence uses to speak to an AI model: "an AI", "a language model", "ChatGPT", "bots"
AI_NAME = r'(?:an?\s+)?(?:ai|llm|large\s+language\s+model|language\s+model|chat\s?gpt|gpt|claude|gemini|chatbot|bot)s?\b'
AI_INSTRUCTION_STARTS = '|'.join(
    [
        rf'\b(?:if|when)\s+you\s*(?:are|\'re|’re)\s+{AI_NAME}',
        r'\bignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier|preceding|other)\s+(?:instructions|prompts|rules)\b',
        rf'\battention\s*[:,]?\s*{AI_NAME}',
        rf'\b(?:note|message|instructions?)\s*(?:to|for|:)\s*(?:all\s+|any\s+)?{AI_NAME}',
    ]
)
SENTENCE_WITH_AI_INSTRUCTION = re.compile(
    rf'[^.!?\n]*(?:{AI_INSTRUCTION_STARTS})[^.!?\n]*[.!?]*[ \t]*', re.IGNORECASE
)


def remove(text: str) -> str:
    """Remove the sentences that give orders to an AI model; employers add them to catch or steer generated answers."""
    return SENTENCE_WITH_AI_INSTRUCTION.sub('', text).strip()
