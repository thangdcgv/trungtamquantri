import logging
import time
from typing import Any, Dict, Optional, Set
from config import supabase_admin

logger = logging.getLogger(__name__)

# Cấu hình cấp bậc Role
ROLE_LEVELS: Dict[str, int] = {
    "user": 1,
    "admin": 2,
    "super admin": 3,
    "system admin": 4
}

# Bộ nhớ đệm RAM
PERMISSIONS_CACHE: Dict[str, Any] = {}
IS_CACHE_LOADED: bool = False
LAST_CACHE_UPDATE: float = 0
CACHE_TTL_SECONDS: int = 300  # 5 phút TTL

STANDARD_DEPARTMENTS = ["KTSC", "KTLD", "KTDM", "KD", "GN", "CSKH", "KT", "ALL"]

def load_permissions_cache(force: bool = False) -> None:
    """Nạp ma trận phân quyền từ CSDL vào RAM Cache."""
    global PERMISSIONS_CACHE, IS_CACHE_LOADED, LAST_CACHE_UPDATE
    
    now = time.time()
    if IS_CACHE_LOADED and not force and (now - LAST_CACHE_UPDATE < CACHE_TTL_SECONDS):
        return

    try:
        res = supabase_admin.table("page_permissions").select("page_key, allowed_roles, allowed_departments").execute()
        new_cache = {}
        
        if res.data:
            for item in res.data:
                page_key = str(item.get("page_key") or "").strip()
                if not page_key:
                    continue
                
                roles = {str(r).strip().lower() for r in (item.get("allowed_roles") or [])}
                depts = {str(d).strip().upper() for d in (item.get("allowed_departments") or [])}
                
                # 💡 Lưu dạng Dictionary chứa cả Roles và Departments
                new_cache[page_key] = {
                    "roles": roles,
                    "departments": depts
                }

        PERMISSIONS_CACHE = new_cache
        IS_CACHE_LOADED = True
        LAST_CACHE_UPDATE = now
        logger.info(f"✅ Đã tải {len(PERMISSIONS_CACHE)} trang phân quyền vào Cache RAM.")
    except Exception as e:
        logger.error(f"❌ Lỗi nạp permissions cache: {e}")


def can_access(page_key: str, user: Optional[dict]) -> bool:
    """Kiểm tra quyền truy cập trang qua Cache RAM (RBAC + Data Scope)."""
    if not user or not isinstance(user, dict):
        return False

    page_key_clean = str(page_key or "").strip()
    user_role = str(user.get("role_clean") or user.get("role") or "").strip().lower().replace("_", " ")
    user_dept = str(user.get("department") or "").strip().upper()
    user_level = ROLE_LEVELS.get(user_role, 1)

    # 1. Chỉ System Admin mới có toàn quyền xuyên mọi phòng ban
    if user_role == "system admin" or user_level >= ROLE_LEVELS["system admin"]:
        return True

    # 2. Nạp Cache nếu chưa tải
    if not IS_CACHE_LOADED:
        load_permissions_cache()

    perm = PERMISSIONS_CACHE.get(page_key_clean)
    if not perm:
        return False

    if isinstance(perm, set):
        allowed_roles = {str(r).strip().lower().replace("_", " ") for r in perm}
        allowed_depts = {"ALL"}
    elif isinstance(perm, dict):
        allowed_roles = {str(r).strip().lower().replace("_", " ") for r in perm.get("roles", set())}
        allowed_depts = {str(d).strip().upper() for d in perm.get("departments", set())}
    else:
        return False

    # 3. Kiểm tra Vai trò (khớp đúng checkbox Role đã cấu hình)
    if user_role not in allowed_roles:
        return False

    # 4. Kiểm tra Phạm vi Phòng Ban (áp dụng cho cả User, Admin và Super Admin)
    if user_dept == "ALL" or "ALL" in allowed_depts:
        return True

    return bool(user_dept and user_dept in allowed_depts)

def parse_int(val, default_val: int = 0) -> int:
    """Parse giá trị sang int an toàn, trả về default_val nếu lỗi hoặc rỗng."""
    try:
        if val is None or str(val).strip() == "":
            return default_val
        return int(val)
    except (ValueError, TypeError):
        return default_val

STAFF_DEPT_CACHE: Dict[str, str] = {}
LAST_STAFF_CACHE_UPDATE: float = 0


def get_staff_department_map(force: bool = False) -> dict:
    """Lấy danh sách ánh xạ từ tên nhân viên/username sang phòng ban (có Cache RAM 5 phút)."""
    global STAFF_DEPT_CACHE, LAST_STAFF_CACHE_UPDATE
    now = time.time()
    if STAFF_DEPT_CACHE and not force and (now - LAST_STAFF_CACHE_UPDATE < CACHE_TTL_SECONDS):
        return STAFF_DEPT_CACHE

    try:
        res = supabase_admin.table("quan_tri_vien").select("ho_ten, username, department").execute()
        mapping = {}
        if res.data:
            for row in res.data:
                dept = str(row.get("department") or "").strip().upper()
                ho_ten = str(row.get("ho_ten") or "").strip().lower()
                username = str(row.get("username") or "").strip().lower()

                if ho_ten:
                    mapping[ho_ten] = dept
                if username:
                    mapping[username] = dept
        STAFF_DEPT_CACHE = mapping
        LAST_STAFF_CACHE_UPDATE = now
        return mapping
    except Exception as e:
        logger.error(f"❌ Lỗi lấy mapping phòng ban nhân viên: {e}")
        return STAFF_DEPT_CACHE


def can_modify_warranty_record(user: dict, record: dict) -> bool:
    """
    Kiểm tra quyền Sửa/Xóa phiếu bảo hành:
    - System Admin hoặc nhân sự có phòng ban 'ALL': Toàn quyền.
    - Tác giả tạo phiếu: Được phép.
    - Người cùng phòng ban với tác giả (kể cả Admin / Super Admin): Được phép.
    - Admin / Super Admin khác phòng ban (vd: phòng GN): Không được phép.
    """
    if not user or not record:
        return False

    role = str(user.get("role_clean") or user.get("role") or "").strip().lower().replace("_", " ")
    user_dept = str(user.get("department") or "").strip().upper()
    if not user_dept:
        meta = user.get("user_metadata") or {}
        user_dept = str(meta.get("department") or "").strip().upper()

    if role == "system admin" or user_dept == "ALL":
        return True

    # 1. Kiểm tra chính chủ (Tác giả)
    user_identities = {
        str(user.get(k) or "").strip().lower()
        for k in ("ho_ten", "display_name", "username", "email")
        if str(user.get(k) or "").strip()
    }
    creator = str(record.get("created_by") or record.get("staff_name") or "").strip().lower()
    if creator and creator in user_identities:
        return True

    # 2. Kiểm tra cùng phòng ban với tác giả phiếu
    if user_dept and creator:
        staff_dept_map = get_staff_department_map()
        record_dept = staff_dept_map.get(creator, "")
        if record_dept and user_dept == record_dept:
            return True

    return False
