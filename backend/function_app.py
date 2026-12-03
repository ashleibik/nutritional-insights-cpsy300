import azure.functions as func
from data_bp import data_bp

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

app.register_functions(data_bp)
