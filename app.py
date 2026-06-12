import streamlit as st
import requests
import json
import websocket

API_URL = "http://localhost:8081"
WS_URL = "ws://localhost:8081" 

st.set_page_config(page_title="Assistant Multi-Agents", page_icon="🤖", layout="wide")

if "conversations" not in st.session_state:
    st.session_state.conversations = {}
if "current_conv_id" not in st.session_state:
    st.session_state.current_conv_id = None

# --- AUTHENTIFICATION ET CHARGEMENT ---
if "api_key" not in st.session_state:
    st.title("🔐 Connexion au Serveur GPU")
    
    with st.form("login_form"):
        api_key = st.text_input("Entrez votre clé API :", type="password")
        submitted = st.form_submit_button("Se connecter", use_container_width=True)
        
        if submitted:
            headers = {"X-API-Key": api_key}
            with st.spinner("Vérification..."):
                res = requests.get(f"{API_URL}/my-jobs", headers=headers)
                if res.status_code == 200:
                    st.session_state["api_key"] = api_key
                    st.session_state["user_info"] = res.json()
                    
                    chats_resp = requests.get(f"{API_URL}/chats", headers=headers)
                    
                    if chats_resp.status_code == 200:
                        chats_res = chats_resp.json()
                        for c in chats_res.get("conversations", []):
                            st.session_state.conversations[c["id"]] = c
                            
                        if not st.session_state.conversations:
                            new_c_resp = requests.post(f"{API_URL}/chats", headers=headers)
                            if new_c_resp.status_code == 200:
                                new_c = new_c_resp.json()
                                st.session_state.conversations[new_c["id"]] = new_c
                                st.session_state.current_conv_id = new_c["id"]
                        else:
                            st.session_state.current_conv_id = list(st.session_state.conversations.keys())[0]
                    else:
                        st.error(f"Erreur API ({chats_resp.status_code}) : {chats_resp.text}")
                        
                    st.rerun()
                else:
                    st.error("Clé API invalide.")
    st.stop()

HEADERS = {"X-API-Key": st.session_state["api_key"]}
user_info = st.session_state["user_info"]

# --- FONCTIONS HELPERS ---
def add_msg_to_db(conv_id, role, content):
    requests.post(f"{API_URL}/chats/{conv_id}/messages", json={"role": role, "content": content}, headers=HEADERS)

def update_title_in_db(conv_id, title):
    requests.put(f"{API_URL}/chats/{conv_id}", json={"title": title}, headers=HEADERS)

# --- SIDEBAR : MENU ET HISTORIQUE ---
with st.sidebar:
    # 1. PROFIL ET TOKENS (EN HAUT)
    st.markdown("### 👤 Profil")
    st.success(f"**{user_info['username']}**\n\nBadge : `{user_info['tier']}`")
    
    # Récupération et affichage du quota de tokens
    quota_resp = requests.get(f"{API_URL}/quota", headers=HEADERS)
    if quota_resp.status_code == 200:
        quota_data = quota_resp.json()
        used = quota_data["used"]
        limit = quota_data["limit"]
        remaining = quota_data["remaining"]
        
        # Barre de progression (clampée entre 0.0 et 1.0 par sécurité)
        progress_val = min(1.0, max(0.0, used / limit if limit > 0 else 0.0))
        st.progress(progress_val)
        st.caption(f"⚡ Tokens restants (1h) : **{remaining} / {limit}**")
    
    st.divider()
    
    # 2. DISCUSSIONS
    st.markdown("### Vos discussions")
    
    # Bouton Nouvelle Discussion sécurisé
    if st.button("➕ Nouvelle discussion", use_container_width=True, type="primary"):
        empty_conv_id = next((cid for cid, cdata in st.session_state.conversations.items() if len(cdata["messages"]) == 0), None)
        
        if empty_conv_id:
            st.session_state.current_conv_id = empty_conv_id
            st.rerun()
        else:
            new_c_resp = requests.post(f"{API_URL}/chats", headers=HEADERS)
            if new_c_resp.status_code == 200:
                new_c = new_c_resp.json()
                st.session_state.conversations[new_c["id"]] = new_c
                st.session_state.current_conv_id = new_c["id"]
                st.rerun() # On rafraîchit uniquement en cas de succès
            else:
                st.error(f"Erreur API ({new_c_resp.status_code}) : {new_c_resp.text}")

    st.write("") 
    
    # Affichage de la liste des discussions
    conv_ids_to_delete = []
    for conv_id, conv_data in list(st.session_state.conversations.items()):
        is_active = (conv_id == st.session_state.current_conv_id)
        btn_type = "secondary" if is_active else "tertiary"
        btn_label = f"💬 {conv_data['title']}" if is_active else f"📝 {conv_data['title']}"
        
        col1, col2 = st.columns([5, 1])
        with col1:
            if st.button(btn_label, key=f"btn_{conv_id}", use_container_width=True, type=btn_type):
                st.session_state.current_conv_id = conv_id
                st.rerun()
        with col2:
            if st.button("🗑️", key=f"del_{conv_id}", help="Supprimer cette discussion"):
                # Suppression propre avec vérification
                del_resp = requests.delete(f"{API_URL}/chats/{conv_id}", headers=HEADERS)
                if del_resp.status_code == 200:
                    conv_ids_to_delete.append(conv_id)

    # Nettoyage state si suppression
    if conv_ids_to_delete:
        for cid in conv_ids_to_delete:
            del st.session_state.conversations[cid]
            if st.session_state.current_conv_id == cid:
                st.session_state.current_conv_id = list(st.session_state.conversations.keys())[0] if st.session_state.conversations else None
        st.rerun()

    # 3. DÉCONNEXION 
    st.write("\n" * 5)
    st.divider()
    if st.button("🚪 Déconnexion", use_container_width=True):
        st.session_state.clear()
        st.rerun()

# --- INTERFACE PRINCIPALE ---
st.title("🤖 Assistant Multi-Agents CY Tech")

tabs_list = ["💬 Discuter", "📊 Mes Jobs", "⚙️ Infos Serveur"]
if user_info["tier"] == "admin":
    tabs_list.append("🕵️ Monitoring (Admin)")

tabs = st.tabs(tabs_list)

# Référence à la discussion courante
current_conv = st.session_state.conversations.get(st.session_state.current_conv_id)
messages = current_conv["messages"] if current_conv else []

# TAB 1 : CHAT
with tabs[0]:
    if not current_conv:
        st.info("Créez une nouvelle discussion dans la barre latérale pour commencer.")
    else:
        st.caption("Décris ton besoin en langage naturel ou colle ton code.")
        
        for message in messages:
            with st.chat_message(message["role"]):
                st.markdown(message["content"])

        if prompt := st.chat_input("Ex: Corrige mon code C++..."):
            
            # Renommage et sauvegarde DB
            if not messages and current_conv["title"] == "Nouvelle discussion":
                new_title = prompt[:30] + "..." if len(prompt) > 30 else prompt
                current_conv["title"] = new_title
                update_title_in_db(current_conv["id"], new_title)

            messages.append({"role": "user", "content": prompt})
            add_msg_to_db(current_conv["id"], "user", prompt)
            
            with st.chat_message("user"):
                st.markdown(prompt)

            with st.chat_message("assistant"):
                with st.spinner("🧠 Analyse de l'intention..."):
                    route_res = requests.post(f"{API_URL}/route", json={"prompt": prompt}, headers=HEADERS)
                    
                if route_res.status_code == 200:
                    routing_data = route_res.json()
                    pipeline_id = routing_data.get("pipeline_id", "tdd_generation")
                    language = routing_data.get("language", "auto")
                    
                    st.toast(f"Pipeline : {pipeline_id} | Langage : {language}", icon="⚙️")
                    
                    if pipeline_id == "code_review":
                        payload = {"student_id": user_info["username"], "raw_code": prompt, "language": language}
                    else:
                        payload = {"task": prompt, "language": language}
                    
                    job_res = requests.post(f"{API_URL}/jobs/{pipeline_id}", json=payload, headers=HEADERS)
                    
                    if job_res.status_code == 200:
                        job_data = job_res.json()
                        job_id = job_data['job_id']
                        
                        status_container = st.empty()
                        
                        try:
                            ws = websocket.create_connection(f"{WS_URL}/ws/jobs/{job_id}")
                            while True:
                                ws_msg = ws.recv()
                                data = json.loads(ws_msg)
                                current_status = data.get("status", "INCONNU")
                                
                                status_container.info(f"🔄 **Statut :** `{current_status}`...")
                                
                                if current_status in ["SUCCESS", "FAILURE"]:
                                    ws.close()
                                    status_container.empty()
                                    
                                    if current_status == "SUCCESS":
                                        result = data.get("result", {})
                                        code = result.get("code") or result.get("improved_code", "")
                                        report = result.get("report", "")
                                        
                                        final_msg = f"✨ **Tâche terminée !** *(Tokens : {result.get('tokens_used', 0)})*\n\n"
                                        if report: final_msg += f"{report}\n\n"
                                        if code: final_msg += f"```{language if language != 'auto' else ''}\n{code}\n```"
                                            
                                    else:
                                        final_msg = f"❌ Le job a échoué : \n```text\n{data.get('error', 'Erreur inconnue')}\n```"
                                        
                                    messages.append({"role": "assistant", "content": final_msg})
                                    add_msg_to_db(current_conv["id"], "assistant", final_msg)
                                    st.rerun()
                                    break
                        except Exception as e:
                            st.error(f"Erreur WebSocket : {e}")
                    else:
                        st.error(f"❌ Erreur {job_res.status_code}")
                else:
                    st.error(f"❌ Erreur de Routage API ({route_res.status_code}) : Le LLM de routage est injoignable.")

# TAB 2 : MES JOBS
with tabs[1]:
    st.subheader("📊 Historique de vos Jobs bruts")
    if st.button("🔄 Rafraîchir l'historique des jobs"):
        jobs_res = requests.get(f"{API_URL}/my-jobs", headers=HEADERS)
        if jobs_res.status_code == 200:
            st.dataframe(jobs_res.json().get("jobs", []), use_container_width=True)

# TAB 3 : INFOS SERVEUR
if user_info["tier"] == "admin" or user_info["tier"] == "researcher":
    with tabs[2]:
        if user_info["tier"] in ["admin", "researcher"]:
            st.subheader("🖥️ Charge actuelle du cluster")
            if st.button("🔄 Actualiser les stats"):
                stats_res = requests.get(f"{API_URL}/queue/stats", headers=HEADERS)
                if stats_res.status_code == 200:
                    st.json(stats_res.json())
        else:
            st.warning("Accès réservé aux chercheurs et admins.")

# TAB 4 : MONITORING ADMIN (Visible uniquement si Admin)
if user_info["tier"] == "admin":
    with tabs[3]:
        st.subheader("🕵️ Panel d'administration : Conversations globales")
        if st.button("🔄 Charger les conversations du serveur"):
            admin_res = requests.get(f"{API_URL}/admin/chats", headers=HEADERS)
            if admin_res.status_code == 200:
                all_chats = admin_res.json().get("all_conversations", [])
                for chat in all_chats:
                    with st.expander(f"👤 {chat['username']} - 💬 {chat['title']} (Dernière act: {chat['last_updated'][:10]})"):
                        for m in chat["messages"]:
                            st.markdown(f"**{m['role'].capitalize()}** : {m['content'][:200]}{'...' if len(m['content'])>200 else ''}")