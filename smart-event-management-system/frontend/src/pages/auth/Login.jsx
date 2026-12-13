import { useState, useEffect } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { motion, AnimatePresence } from "framer-motion";
import toast from "react-hot-toast";
import { FiMail, FiLock, FiEye, FiEyeOff, FiCalendar, FiCheckCircle, FiArrowLeft } from "react-icons/fi";
import ThemeToggle from "../../components/common/ThemeToggle.jsx";
import PageTransition from "../../components/common/PageTransition.jsx";
import OTPInput from "../../components/common/OTPInput.jsx";
import TestUsersModal, { DEMO_ACCOUNTS, DEMO_ACCOUNTS_ENABLED } from "../../components/auth/TestUsersModal.jsx";
import { useAuth } from "../../context/AuthContext.jsx";
import { authService } from "../../api/services.js";

const VALID_ROLES = ["student", "faculty", "volunteer", "admin"];

export default function Login() {
  const { user, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();

  const getDashboardDestination = (currUser) => {
    const userRole = (currUser?.role || "").toLowerCase();
    const status = (currUser?.approval_status || (userRole === "admin" ? "APPROVED" : "PENDING")).toUpperCase();
    if (userRole !== "admin" && status !== "APPROVED" && status !== "ACTIVE") {
      return "/awaiting-approval";
    }
    if (userRole === "admin") return "/admin/dashboard";
    if (userRole === "faculty") return "/faculty/dashboard";
    if (userRole === "volunteer") return "/volunteer/dashboard";
    return "/student/dashboard";
  };

  // If already logged in, redirect away from /login
  useEffect(() => {
    if (user) {
      navigate(getDashboardDestination(user), { replace: true });
    }
  }, [user, navigate]);

  const getInitialRole = () => {
    const params = new URLSearchParams(location.search);
    const qRole = params.get("role")?.toLowerCase();
    if (qRole && VALID_ROLES.includes(qRole)) return qRole;
    if (location.state?.role && VALID_ROLES.includes(location.state.role.toLowerCase())) {
      return location.state.role.toLowerCase();
    }
    return "student";
  };

  const [role, setRole] = useState(getInitialRole);

  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const qRole = params.get("role")?.toLowerCase();
    if (qRole && VALID_ROLES.includes(qRole)) {
      setRole(qRole);
    } else if (location.state?.role && VALID_ROLES.includes(location.state.role.toLowerCase())) {
      setRole(location.state.role.toLowerCase());
    }
  }, [location.search, location.state]);

  // Test users modal state
  const [isTestModalOpen, setIsTestModalOpen] = useState(false);

  // Password state
  const [form, setForm] = useState({ email: "", password: "", remember_me: false });
  const [showPassword, setShowPassword] = useState(false);

  const [errors, setErrors] = useState({});
  const [submitting, setSubmitting] = useState(false);

  const update = (field) => (e) =>
    setForm((f) => ({ ...f, [field]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));

  const getAuthErrorMessage = (err) => {
    if (!err) return "Login failed. Please check your credentials.";
    if (err.code === "ERR_NETWORK" || err.message === "Network Error") {
      return "Authentication server is unavailable. Please make sure the EventSphere backend is running.";
    }
    const status = err.response?.status;
    const detail = err.response?.data?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail.length > 0) return detail[0].message || detail[0];
    if (status === 401) return "Invalid email or password.";
    if (status === 403) return "Your account does not have permission for this role, or email is unverified.";
    if (status === 404) return "Account not found. Please register first.";
    if (status >= 500) return "Authentication service encountered an error. Please try again.";
    if (err.message) return err.message;
    return "Login failed. Please check your credentials.";
  };

  const handleUseAccount = (account) => {
    setRole(account.role);
    setForm((f) => ({ ...f, email: account.email, password: account.password }));
    setIsTestModalOpen(false);
    toast.success(`${account.label} demo account loaded`);
  };

  const handleLoginNow = async (account) => {
    setRole(account.role);
    setForm((f) => ({ ...f, email: account.email, password: account.password }));
    setSubmitting(true);
    try {
      const user = await login({
        email: account.email,
        password: account.password,
        role: account.role,
        remember_me: form.remember_me,
      });
      setIsTestModalOpen(false);
      toast.success(`Welcome back, ${user?.name ? user.name.split(" ")[0] : "User"}!`);
      const userRole = (user?.role || "").toLowerCase();
      const defaultDest = getDashboardDestination(user);
      const fromPath = location.state?.from?.pathname;
      const isAuthorizedFrom = fromPath &&
        fromPath !== "/login" &&
        fromPath !== "/" &&
        (fromPath.startsWith(`/${userRole}`) || fromPath.startsWith("/events"));
      const returnUrl = isAuthorizedFrom
        ? `${fromPath}${location.state.from.search || ""}`
        : defaultDest;
      navigate(returnUrl, { replace: true });
    } catch (err) {
      if (!err.response) {
        toast.error(err.message || "Login failed. Please try again.");
        return;
      }
      const msg = getAuthErrorMessage(err);
      toast.error(msg);
      if (err.response?.data?.detail === "Please verify your email first") {
        navigate("/verify-email", { state: { email: account.email } });
      }
    } finally {
      setSubmitting(false);
    }
  };

  const validatePasswordForm = () => {
    const e = {};
    if (!/^\S+@\S+\.\S+$/.test(form.email)) e.email = "Enter a valid email address";
    if (!form.password) e.password = "Password is required";
    setErrors(e);
    return Object.keys(e).length === 0;
  };

  const handlePasswordSubmit = async (e) => {
    e.preventDefault();
    if (!validatePasswordForm()) return;
    setSubmitting(true);
    try {
      const payload = {
        ...form,
        role,
      };
      const user = await login(payload);
      toast.success(`Welcome back, ${user?.name ? user.name.split(" ")[0] : "User"}!`);
      const userRole = (user?.role || "").toLowerCase();
      const defaultDest = getDashboardDestination(user);
      const fromPath = location.state?.from?.pathname;
      const isAuthorizedFrom = fromPath &&
        fromPath !== "/login" &&
        fromPath !== "/" &&
        (fromPath.startsWith(`/${userRole}`) || fromPath.startsWith("/events"));
      const returnUrl = isAuthorizedFrom
        ? `${fromPath}${location.state.from.search || ""}`
        : defaultDest;
      navigate(returnUrl, { replace: true });
    } catch (err) {
      const msg = getAuthErrorMessage(err);
      toast.error(msg);
      if (err.response?.data?.detail === "Please verify your email first") {
        navigate("/verify-email", { state: { email: form.email } });
      }
    } finally {
      setSubmitting(false);
    }
  };


  const inputIconStyle = {
    position: "absolute",
    left: 12,
    top: "50%",
    transform: "translateY(-50%)",
    color: "var(--text-muted)",
    pointerEvents: "none",
    fontSize: 16,
  };

  return (
    <PageTransition>
      <div
        className="auth-shell"
        style={{
          position: "relative",
          minHeight: "100dvh",
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          padding: "max(24px, calc(env(safe-area-inset-top, 0px) + 24px)) max(16px, env(safe-area-inset-right, 0px)) max(32px, calc(env(safe-area-inset-bottom, 0px) + 24px)) max(16px, env(safe-area-inset-left, 0px))",
          overflowX: "hidden",
          width: "100%",
          boxSizing: "border-box",
        }}
      >
        {/* Ambient Blurred Background Lights */}
        <div
          aria-hidden
          style={{
            position: "absolute",
            inset: 0,
            overflow: "hidden",
            pointerEvents: "none",
            zIndex: 0,
          }}
        >
          <div
            style={{
              position: "absolute",
              top: -100,
              left: "20%",
              width: 450,
              height: 450,
              borderRadius: "50%",
              background: "rgba(139, 92, 246, 0.16)",
              filter: "blur(80px)",
            }}
          />
          <div
            style={{
              position: "absolute",
              bottom: -80,
              right: "20%",
              width: 400,
              height: 400,
              borderRadius: "50%",
              background: "rgba(99, 102, 241, 0.14)",
              filter: "blur(90px)",
            }}
          />
        </div>

        {/* Floating Theme Switcher */}
        <div style={{ position: "absolute", top: "max(20px, calc(env(safe-area-inset-top, 0px) + 16px))", right: "max(20px, calc(env(safe-area-inset-right, 0px) + 16px))", zIndex: 10 }}>
          <ThemeToggle />
        </div>

        {/* Login Island Card */}
        <motion.div
          initial={{ opacity: 0, scale: 0.98 }}
          animate={{ opacity: 1, scale: 1 }}
          transition={{ duration: 0.25, ease: "easeOut" }}
          className="glass-card auth-card float-card"
          style={{
            width: "100%",
            maxWidth: 460,
            padding: "clamp(22px, 5vw, 36px) clamp(14px, 4vw, 32px)",
            borderRadius: "26px",
            background: "var(--bg-elevated)",
            border: "1.5px solid rgba(139, 92, 246, 0.3)",
            boxShadow: "0 24px 60px rgba(0, 0, 0, 0.4), 0 0 35px rgba(139, 92, 246, 0.18)",
            position: "relative",
            zIndex: 2,
          }}
        >
          {/* Back button */}
        <button
          type="button"
          onClick={() => {
            if (window.history.state && typeof window.history.state.idx === "number" && window.history.state.idx > 0) {
              navigate(-1);
            } else {
              navigate("/");
            }
          }}
          aria-label="Go back"
          title="Go back"
          style={{
            position: "absolute",
            top: 16,
            left: 16,
            width: 44,
            height: 44,
            minWidth: 44,
            minHeight: 44,
            borderRadius: 12,
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            background: "var(--bg-glass)",
            border: "1px solid var(--border-color)",
            color: "var(--text-secondary)",
            cursor: "pointer",
            zIndex: 3,
          }}
        >
          <FiArrowLeft size={18} />
        </button>

        {/* Header */}
          <div style={{ textAlign: "center", marginBottom: 20 }}>
            <Link
              to="/"
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: 10,
                fontWeight: 800,
                fontSize: 18,
                marginBottom: 16,
              }}
            >
              <motion.img
                src="/eventsphere-emblem.png"
                alt="EventSphere Logo"
                whileHover={{ scale: 1.08, rotate: 6 }}
                style={{
                  width: 38,
                  height: 38,
                  objectFit: "contain",
                  filter: "drop-shadow(0 4px 14px rgba(139, 92, 246, 0.4))",
                }}
              />
              <span>
                Event<span className="text-gradient">Sphere</span>
              </span>
            </Link>
            <h1 style={{ fontSize: 22, fontWeight: 700, marginBottom: 4 }}>Welcome back</h1>
            <p style={{ fontSize: 13.5, color: "var(--text-secondary)", margin: 0 }}>
              Sign in to continue to your dashboard
            </p>
          </div>

          {/* Role Pill Switcher */}
          <div
            style={{
              display: "flex",
              background: "var(--bg-base)",
              borderRadius: 999,
              padding: 4,
              marginBottom: 16,
              border: "1px solid var(--border-color)",
              overflowX: "auto",
              scrollbarWidth: "none",
              WebkitOverflowScrolling: "touch",
              maxWidth: "100%",
            }}
          >
            {[
              { id: "student", label: "Student" },
              { id: "faculty", label: "Faculty" },
              { id: "volunteer", label: "Volunteer" },
              { id: "admin", label: "Admin" },
            ].map((r) => (
              <button
                key={r.id}
                type="button"
                onClick={() => {
                  setRole(r.id);
                  navigate(`/login?role=${r.id}`, { replace: true });
                }}
                className="btn btn-sm"
                style={{
                  flex: 1,
                  minWidth: "max-content",
                  background: role === r.id ? "var(--gradient-primary)" : "transparent",
                  color: role === r.id ? "#fff" : "var(--text-secondary)",
                  borderRadius: 999,
                  transition: "all 0.2s ease",
                  fontWeight: role === r.id ? 600 : 500,
                  fontSize: 12,
                  padding: "6px 8px",
                  minHeight: 38,
                }}
              >
                {r.label}
              </button>
            ))}
          </div>

          {/* Firebase Authentication */}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              gap: 8,
              padding: "9px 12px",
              marginBottom: 18,
              borderRadius: 10,
              background: "rgba(139, 92, 246, 0.08)",
              border: "1px solid rgba(139, 92, 246, 0.22)",
              color: "var(--text-secondary)",
              fontSize: 12.5,
            }}
          >
            <FiCheckCircle size={14} style={{ color: "#8b5cf6" }} />
            Email and password are secured by Firebase Authentication
          </div>

          {/* METHOD 1: PASSWORD LOGIN */}
          <form onSubmit={handlePasswordSubmit}>
              <div className="form-group">
                <label className="form-label">Email Address</label>
                <div style={{ position: "relative" }}>
                  <FiMail style={inputIconStyle} />
                  <input
                    className="form-input"
                    style={{ paddingLeft: 40 }}
                    type="email"
                    value={form.email}
                    onChange={update("email")}
                    placeholder="you@college.edu"
                    required
                  />
                </div>
                {errors.email && <span className="form-error">{errors.email}</span>}
              </div>

              <div className="form-group">
                <label className="form-label">Password</label>
                <div style={{ position: "relative" }}>
                  <FiLock style={inputIconStyle} />
                  <input
                    className="form-input"
                    style={{ paddingLeft: 40, paddingRight: 40 }}
                    type={showPassword ? "text" : "password"}
                    value={form.password}
                    onChange={update("password")}
                    placeholder="••••••••"
                    required
                  />
                  <button
                    type="button"
                    onClick={(e) => {
                      e.preventDefault();
                      e.stopPropagation();
                      setShowPassword((s) => !s);
                    }}
                    style={{
                      position: "absolute",
                      right: 8,
                      top: 0,
                      bottom: 0,
                      margin: "auto 0",
                      background: "none",
                      border: "none",
                      color: "var(--text-muted)",
                      cursor: "pointer",
                      pointerEvents: "auto",
                      zIndex: 10,
                      width: 40,
                      height: 40,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      padding: 0,
                    }}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                  >
                    {showPassword ? <FiEye size={18} color="#8b5cf6" /> : <FiEyeOff size={18} />}
                  </button>
                </div>
                {errors.password && <span className="form-error">{errors.password}</span>}
              </div>

              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 20 }}>
                <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, color: "var(--text-secondary)", cursor: "pointer" }}>
                  <input type="checkbox" checked={form.remember_me} onChange={update("remember_me")} />
                  Remember me
                </label>
                <Link to="/forgot-password" replace style={{ fontSize: 13, color: "#8b5cf6", fontWeight: 600 }}>
                  Forgot password?
                </Link>
              </div>

              <button className="btn btn-primary" style={{ width: "100%" }} disabled={submitting}>
                {submitting ? "Logging in..." : "Login with Password"}
              </button>
          </form>

          {/* Footer link to Register */}
          <div style={{ textAlign: "center", marginTop: 22, fontSize: 13.5, color: "var(--text-secondary)" }}>
            Don't have an account?{" "}
            <Link to="/register" replace style={{ color: "#8b5cf6", fontWeight: 600 }}>
              Register here
            </Link>
          </div>

          {/* Demo Accounts Section (1-click per role for project showcase; disable via VITE_ENABLE_DEMO_ACCOUNTS=false) */}
          {DEMO_ACCOUNTS_ENABLED && (
            <div
              style={{
                marginTop: 20,
                paddingTop: 18,
                borderTop: "1px dashed var(--border-color)",
                textAlign: "center",
              }}
            >
              <p style={{ margin: "0 0 10px", fontSize: 12, fontWeight: 600, color: "var(--text-secondary)", letterSpacing: "0.02em" }}>
                Quick Demo Login (1 Account Per Role)
              </p>
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
                  gap: 8,
                  marginBottom: 12,
                }}
              >
                {DEMO_ACCOUNTS.map((acc) => (
                  <button
                    key={acc.role}
                    type="button"
                    disabled={submitting}
                    onClick={() => handleLoginNow(acc)}
                    style={{
                      background: acc.gradient,
                      border: `1px solid ${acc.color}45`,
                      color: "var(--text-primary)",
                      borderRadius: 10,
                      padding: "9px 10px",
                      fontSize: 12.5,
                      fontWeight: 600,
                      cursor: submitting ? "not-allowed" : "pointer",
                      display: "inline-flex",
                      alignItems: "center",
                      justifyContent: "center",
                      gap: 6,
                      transition: "all 0.2s ease",
                      opacity: submitting ? 0.65 : 1,
                    }}
                  >
                    <span>{acc.icon}</span>
                    <span>{acc.label}</span>
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => setIsTestModalOpen(true)}
                style={{
                  background: "var(--bg-glass)",
                  border: "1px solid rgba(139, 92, 246, 0.3)",
                  color: "var(--text-primary)",
                  borderRadius: 12,
                  padding: "7px 16px",
                  fontSize: 12.5,
                  fontWeight: 600,
                  cursor: "pointer",
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 8,
                  transition: "all 0.2s ease",
                }}
                onMouseEnter={(e) => {
                  e.currentTarget.style.borderColor = "#8b5cf6";
                  e.currentTarget.style.background = "rgba(139, 92, 246, 0.1)";
                }}
                onMouseLeave={(e) => {
                  e.currentTarget.style.borderColor = "rgba(139, 92, 246, 0.3)";
                  e.currentTarget.style.background = "var(--bg-glass)";
                }}
              >
                <span>🧪</span>
                <span>View Demo Credentials</span>
              </button>
            </div>
          )}
        </motion.div>

        {/* Interactive Glassmorphism Test Users Modal */}
        {DEMO_ACCOUNTS_ENABLED && (
          <TestUsersModal
            isOpen={isTestModalOpen}
            onClose={() => setIsTestModalOpen(false)}
            onUseAccount={handleUseAccount}
            onLoginNow={handleLoginNow}
            isLoggingIn={submitting}
          />
        )}
      </div>
    </PageTransition>
  );
}
