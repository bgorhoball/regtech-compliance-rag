from dotenv import load_dotenv
from langchain_google_genai import GoogleGenerativeAIEmbeddings
load_dotenv()

emb = GoogleGenerativeAIEmbeddings(model="models/gemini-embedding-001")
v = emb.embed_query("What is customer due diligence?")
print(f"dimension: {len(v)}")
print(f"first 5 values: {v[:5]}")