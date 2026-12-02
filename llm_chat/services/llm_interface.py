"""The provider clients. Calls go through services/generation, which records
each one; the clients here only hold credentials and the capturing HTTP
client (services/generation/capture.py)."""
from dataclasses import dataclass
from typing import Dict

import requests

from .generation import capture

# Provider clients (optional imports)
try:
    from openai import OpenAI
except ImportError:
    OpenAI = None

try:
    from anthropic import Anthropic
except ImportError:
    Anthropic = None


@dataclass
class GeminiKey:
    """Gemini is called over plain REST (generation/adapters.py): its "client"
    is the API key."""
    api_key: str


class LLMInterface:
    """The provider clients, set up once from the app's config; calls go
    through services/generation."""
    _provider_clients: Dict[str, object] = {}

    @classmethod
    def initialize_clients(cls, config):
        """Initialize provider clients based on the API keys in the app config."""
        # OpenAI
        openai_key = config.get('OPENAI_API_KEY')
        if OpenAI and openai_key and openai_key.strip() and openai_key != 'your_openai_key_here':
            try:
                cls._provider_clients['openai'] = OpenAI(api_key=openai_key, max_retries=0,
                                                         http_client=capture.http())
                print("✓ OpenAI client initialized successfully")
            except Exception as e:
                print(f"✗ Could not initialize OpenAI client: {e}")
        else:
            reasons = []
            if not OpenAI:
                reasons.append("OpenAI library not installed")
            if not openai_key:
                reasons.append("No API key found")
            elif not openai_key.strip():
                reasons.append("API key is empty")
            elif openai_key == 'your_openai_key_here':
                reasons.append("Using placeholder value")
            print(f"✗ OpenAI API key not configured or invalid: {', '.join(reasons)}")

        # Anthropic
        anthropic_key = config.get('ANTHROPIC_API_KEY')
        if Anthropic and anthropic_key and anthropic_key.strip() and anthropic_key != 'your_anthropic_key_here':
            try:
                cls._provider_clients['anthropic'] = Anthropic(api_key=anthropic_key, max_retries=0,
                                                               http_client=capture.http())
                print("✓ Anthropic client initialized successfully")
            except Exception as e:
                print(f"✗ Could not initialize Anthropic client: {e}")
        else:
            reasons = []
            if not Anthropic:
                reasons.append("Anthropic library not installed")
            if not anthropic_key:
                reasons.append("No API key found")
            elif not anthropic_key.strip():
                reasons.append("API key is empty")
            elif anthropic_key == 'your_anthropic_key_here':
                reasons.append("Using placeholder value")
            print(f"✗ Anthropic API key not configured or invalid: {', '.join(reasons)}")

        # Google
        google_key = config.get('GOOGLE_API_KEY')
        if google_key and google_key.strip() and google_key != 'your_google_api_key_here':
            cls._provider_clients['google'] = GeminiKey(google_key.strip())
            print("✓ Google (Gemini REST) key configured")
        else:
            print("✗ Google API key not configured or invalid")

        # Local Ollama
        ollama_host = config['OLLAMA_HOST']
        try:
            ollama_url = f"{ollama_host}/api/tags"
            response = requests.get(ollama_url, timeout=2)
            if response.status_code == 200:
                cls._provider_clients['local'] = True
                models = response.json().get('models', [])
                model_names = [m['name'] for m in models]
                print(f"✓ Ollama server detected at {ollama_host} with models: {model_names}")
            else:
                print(f"✗ Ollama server at {ollama_host} responded but with an error")
        except requests.exceptions.RequestException:
            print(f"✗ Ollama server not available at {ollama_host}")

        print("\n=== LLM Client Status ===")
        print(f"Initialized providers: {list(cls._provider_clients.keys())}")
        for provider in ['openai', 'anthropic', 'google', 'local']:
            status = "✓ AVAILABLE" if provider in cls._provider_clients else "✗ NOT AVAILABLE"
            print(f"{provider}: {status}")
        print("========================\n")
