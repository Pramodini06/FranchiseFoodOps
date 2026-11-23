# FoodOps – Food Business Operations Platform

One platform. Every outlet. Smarter operations.

React + Vite + Tailwind CSS + React Router + Lucide + Recharts. The frontend uses the FastAPI service in `../backend` for authentication, branch-scoped operations, procurement, analytics and monitoring.

## Run
    npm install
    npm run dev        # http://localhost:5173
    npm run build      # production build

## Demo logins (password: `demo1234`)
admin@franchiseops.ai · owner@franchiseops.ai · manager@franchiseops.ai · staff@franchiseops.ai

## Data notes
- Attendance, shifts and employee designation/shift metadata are preview modules; edits persist in browser storage per signed-in account, but are not saved to the backend or shared with other devices. Inventory, recipes, suppliers, purchases, expenses and feedback use the backend.
- Branch, menu, order and account data continue to use the existing API. Frontend navigation filters complement, but do not replace, backend authorization.
- Analytics uses saved branch, order, menu and current inventory records when the API is available; attendance remains an explicitly marked sample preview.
- Operational alerts combine saved outlet/order/inventory signals with preview-only attendance alerts. Dismissals and read state persist in browser storage per signed-in account.
- The Business Assistant uses the rule-based, role-scoped `/assistant/ask` endpoint for supported saved-data questions. Attendance answers use labeled sample previews; this is not a generative AI integration.
- Food images use emoji placeholders; an image URL can be entered in the menu item editor.
