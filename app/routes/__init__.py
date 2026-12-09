from app.routes.public import public
from app.routes.auth import auth
from app.routes.teacher import teacher
from app.routes.admin import admin
from app.routes.content import content
from app.routes.analytics import analytics
from app.routes.toolbase import tools
from app.routes.portal import portal

# All blueprints, ready for registration in the app factory
all_blueprints = [public, auth, teacher, admin, content, analytics, tools, portal]
