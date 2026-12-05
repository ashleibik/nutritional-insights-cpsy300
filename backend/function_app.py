import azure.functions as func
from auth_bp import auth_bp
from data_bp import data_bp

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

app.register_functions(data_bp)   # Habin: blob trigger cache, /api/insights, /api/recipes
app.register_functions(auth_bp)   # Seksan: /api/auth/register, login, me, GitHub OAuth
