# Vercel deployment scope sentinel

The `ghostcap-agentic-web-2027` Vercel project is a separate static-site deployment. This feature branch contains the independent witness application, not that static site. The `vercel.json` file keeps the static-site project from trying to build this branch, while preserving its intended release and static-site branches.
