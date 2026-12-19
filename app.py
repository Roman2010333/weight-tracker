
from datetime import datetime, date, timedelta
from pathlib import Path
import math
import os
import re
import secrets
import shutil
import uuid

from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, session, abort, send_from_directory
)

from flask_login import (
    LoginManager, UserMixin, login_user,
    logout_user, login_required, current_user
)

from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from PIL import Image, ImageOps


# Настройки приложения

BASE_DIR = Path(__file__).resolve().parent

INSTANCE_DIR = Path(
    os.environ.get("WEIGHT_TRACKER_INSTANCE", BASE_DIR / "instance")
).resolve()

INSTANCE_DIR.mkdir(parents=True, exist_ok=True)

UPLOAD_FOLDER = INSTANCE_DIR / "uploads"
UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)

key_file = INSTANCE_DIR / ".secret_key"

if not key_file.exists():
    try:
        with key_file.open("x", encoding="utf-8") as file:
            file.write(secrets.token_hex(32))
    except FileExistsError:
        pass

app = Flask(__name__, instance_path=str(INSTANCE_DIR))

app.config["SECRET_KEY"] = (
    os.environ.get("SECRET_KEY")
    or key_file.read_text(encoding="utf-8").strip()
)

app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///database.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("COOKIE_SECURE") == "1"
app.config["PRIVATE_UPLOAD_FOLDER"] = str(UPLOAD_FOLDER)

db = SQLAlchemy(app)

login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Сначала войдите в аккаунт."
login_manager.login_message_category = "warning"
login_manager.session_protection = "strong"


# Модели базы данных

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(150), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    height = db.Column(db.Float)
    age = db.Column(db.Integer)

    records = db.relationship(
        "WeightRecord", backref="author",
        cascade="all, delete-orphan"
    )

    photos = db.relationship(
        "PhotoRecord", backref="author",
        cascade="all, delete-orphan"
    )


class WeightRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    weight = db.Column(db.Float, nullable=False)
    date = db.Column(db.DateTime, nullable=False, default=datetime.now)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)


class PhotoRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    date = db.Column(db.DateTime, nullable=False, default=datetime.now)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)


class WeightGoal(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, db.ForeignKey("user.id"),
        unique=True, nullable=False
    )
    target_weight = db.Column(db.Float, nullable=False)
    start_weight = db.Column(db.Float, nullable=False)


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (ValueError, TypeError):
        return None


# Защита форм

def csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_urlsafe(32)

    return session["_csrf_token"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        token = request.form.get("csrf_token", "")
        saved_token = session.get("_csrf_token", "")

        if not token or not saved_token:
            abort(400, description="Обновите страницу и повторите действие.")

        if not secrets.compare_digest(
            token.encode("utf-8"),
            saved_token.encode("utf-8")
        ):
            abort(400, description="Неверный защитный токен.")


@app.after_request
def secure_response(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"

    if response.mimetype == "text/html" or request.endpoint == "private_photo":
        response.headers["Cache-Control"] = "private, no-store"

    return response


@app.errorhandler(400)
def bad_request(error):
    return render_template(
        "error.html", message=error.description
    ), 400


@app.errorhandler(413)
def large_file(error):
    return render_template(
        "error.html",
        message="Максимальный размер запроса — 10 МБ."
    ), 413


# Проверка введённых данных

def check_number(value, name, minimum, maximum, required=False):
    value = (value or "").strip().replace(",", ".")

    if not value:
        if required:
            raise ValueError(f"Заполните поле «{name}».")
        return None

    try:
        number = float(value)
    except ValueError:
        raise ValueError(f"Поле «{name}» должно быть числом.")

    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(
            f"Поле «{name}» должно быть от {minimum} до {maximum}."
        )

    return number


def check_age(value):
    age = check_number(value, "Возраст", 18, 120)

    if age is not None:
        if not age.is_integer():
            raise ValueError("Возраст должен быть целым числом.")
        return int(age)

    return None


def check_date(value):
    if not value:
        return datetime.now()

    try:
        result = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError("Некорректная дата.")

    if result.date() > date.today():
        raise ValueError("Дата не может быть позже сегодняшней.")

    if result.year < 1900:
        raise ValueError("Некорректный год.")

    return result


# Расчёт индекса массы тела

def calculate_bmi(weight, height):
    if weight is None or height is None:
        return None

    if weight <= 0 or height <= 0:
        return None

    height_m = height / 100
    bmi = weight / height_m ** 2

    return round(bmi, 1)


def get_bmi_status(bmi):
    if bmi is None:
        return ""

    if bmi < 18.5:
        return "Дефицит массы тела"
    elif bmi < 25:
        return "Нормальная масса тела"
    elif bmi < 30:
        return "Избыточная масса тела"
    else:
        return "Ожирение"


# Расчёт прогресса достижения цели

def calculate_goal_progress(start, target, current):
    if start == target:
        remaining = round(abs(target - current), 1)
        reached = current == target

        return (100.0 if reached else 0.0), remaining, reached

    progress = (current - start) / (target - start) * 100
    progress = max(0, min(100, progress))

    if target < start:
        reached = current <= target
    else:
        reached = current >= target

    remaining = 0 if reached else abs(target - current)

    return round(progress, 1), round(remaining, 1), reached


# Расчёт изменения веса за выбранный период

def calculate_weight_change(records, days, today=None):
    if today is None:
        today = date.today()

    start_date = today - timedelta(days=days - 1)

    selected = []

    for record in records:
        if start_date <= record.date.date() <= today:
            selected.append(record)

    selected.sort(key=lambda record: (record.date, record.id or 0))

    if len(selected) < 2:
        return None

    first = selected[0]
    last = selected[-1]

    if first.date.date() == last.date.date():
        return None

    return round(last.weight - first.weight, 1)


# Главная страница

@app.route("/", methods=["GET", "POST"])
@login_required
def index():
    if request.method == "POST":
        try:
            weight = check_number(
                request.form.get("weight"), "Вес", 20, 500, True
            )
            record_date = check_date(request.form.get("date"))

            record = WeightRecord(
                weight=weight,
                date=record_date,
                user_id=current_user.id
            )

            db.session.add(record)
            db.session.commit()

            flash("Измерение сохранено!", "success")

        except ValueError as error:
            flash(str(error), "danger")

        return redirect(url_for("index"))

    records = WeightRecord.query.filter_by(
        user_id=current_user.id
    ).order_by(
        WeightRecord.date.desc(),
        WeightRecord.id.desc()
    ).all()

    current_weight = records[0].weight if records else None

    bmi = calculate_bmi(current_weight, current_user.height)
    bmi_status = get_bmi_status(bmi)

    if bmi is not None and current_user.age is not None:
        if current_user.age < 18:
            bmi_status = "Требуется оценка по возрастным нормативам"

    goal = WeightGoal.query.filter_by(
        user_id=current_user.id
    ).first()

    goal_percent = None
    goal_remaining = None
    goal_reached = False

    if goal and current_weight is not None:
        goal_percent, goal_remaining, goal_reached = calculate_goal_progress(
            goal.start_weight,
            goal.target_weight,
            current_weight
        )

    week_change = calculate_weight_change(records, 7)
    month_change = calculate_weight_change(records, 30)

    return render_template(
        "index.html",
        records=records,
        current_weight=current_weight,
        bmi=bmi,
        bmi_status=bmi_status,
        goal=goal,
        goal_percent=goal_percent,
        goal_remaining=goal_remaining,
        goal_reached=goal_reached,
        week_change=week_change,
        month_change=month_change,
        today=date.today().isoformat()
    )


# Обновление личных данных

@app.route("/update_profile", methods=["POST"])
@login_required
def update_profile():
    try:
        height = check_number(
            request.form.get("height"), "Рост", 80, 250
        )

        age = check_age(request.form.get("age"))

        if height is not None:
            current_user.height = height

        if age is not None:
            current_user.age = age

        db.session.commit()
        flash("Параметры профиля обновлены.", "success")

    except ValueError as error:
        flash(str(error), "danger")

    return redirect(url_for("index"))


# Удаление измерения

@app.route("/delete/<int:id>", methods=["POST"])
@login_required
def delete_record(id):
    record = WeightRecord.query.filter_by(
        id=id, user_id=current_user.id
    ).first_or_404()

    db.session.delete(record)
    db.session.commit()

    flash("Измерение удалено.", "info")

    return redirect(url_for("index"))


# Установка цели

@app.route("/set_goal", methods=["POST"])
@login_required
def set_goal():
    try:
        target = check_number(
            request.form.get("target_weight"),
            "Целевой вес", 20, 500, True
        )

        latest = WeightRecord.query.filter_by(
            user_id=current_user.id
        ).order_by(
            WeightRecord.date.desc(),
            WeightRecord.id.desc()
        ).first()

        if latest is None:
            raise ValueError("Сначала добавьте измерение веса.")

        goal = WeightGoal.query.filter_by(
            user_id=current_user.id
        ).first()

        if goal:
            goal.target_weight = target
            goal.start_weight = latest.weight
        else:
            goal = WeightGoal(
                user_id=current_user.id,
                target_weight=target,
                start_weight=latest.weight
            )
            db.session.add(goal)

        db.session.commit()
        flash("Цель сохранена!", "success")

    except ValueError as error:
        flash(str(error), "danger")

    return redirect(url_for("index"))


@app.route("/remove_goal", methods=["POST"])
@login_required
def remove_goal():
    goal = WeightGoal.query.filter_by(
        user_id=current_user.id
    ).first()

    if goal:
        db.session.delete(goal)
        db.session.commit()

        flash("Цель удалена.", "info")

    return redirect(url_for("index"))


# Сохранение фотографии

def save_photo(file):
    if not file or not file.filename:
        raise ValueError("Выберите фотографию.")

    filename = f"{current_user.id}_{uuid.uuid4().hex}.jpg"
    path = UPLOAD_FOLDER / filename

    try:
        with Image.open(file.stream) as image:
            if image.format not in ("JPEG", "PNG", "WEBP"):
                raise ValueError("Допустимые форматы: JPG, PNG и WEBP.")

            if image.width * image.height > 20_000_000:
                raise ValueError("Слишком большое разрешение фотографии.")

            image = ImageOps.exif_transpose(image)

            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")

            image.info.clear()
            image.save(path, format="JPEG", quality=88)

    except (OSError, Image.DecompressionBombError):
        path.unlink(missing_ok=True)
        raise ValueError("Не удалось открыть или сохранить изображение.")

    return filename


# Фотодневник

@app.route("/photos", methods=["GET", "POST"])
@login_required
def photos():
    if request.method == "POST":
        filename = None

        try:
            photo_date = check_date(request.form.get("date"))
            filename = save_photo(request.files.get("photo"))

            photo = PhotoRecord(
                filename=filename,
                date=photo_date,
                user_id=current_user.id
            )

            db.session.add(photo)
            db.session.commit()

            flash("Фотография добавлена!", "success")

        except ValueError as error:
            db.session.rollback()

            if filename:
                (UPLOAD_FOLDER / filename).unlink(missing_ok=True)

            flash(str(error), "danger")

        except Exception:
            db.session.rollback()

            if filename:
                (UPLOAD_FOLDER / filename).unlink(missing_ok=True)

            app.logger.exception("Ошибка сохранения фотографии")
            flash("Не удалось сохранить фотографию.", "danger")

        return redirect(url_for("photos"))

    user_photos = PhotoRecord.query.filter_by(
        user_id=current_user.id
    ).order_by(
        PhotoRecord.date.desc(),
        PhotoRecord.id.desc()
    ).all()

    return render_template(
        "photos.html",
        photos=user_photos,
        today=date.today().isoformat()
    )


# Просмотр фотографии владельцем

@app.route("/photo/<int:photo_id>")
@login_required
def private_photo(photo_id):
    photo = PhotoRecord.query.filter_by(
        id=photo_id, user_id=current_user.id
    ).first_or_404()

    if Path(photo.filename).name != photo.filename:
        abort(404)

    formats = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp"
    }

    suffix = Path(photo.filename).suffix.lower()

    if suffix not in formats:
        abort(404)

    return send_from_directory(
        UPLOAD_FOLDER,
        photo.filename,
        mimetype=formats[suffix]
    )


# Удаление фотографии

@app.route("/delete_photo/<int:id>", methods=["POST"])
@login_required
def delete_photo(id):
    photo = PhotoRecord.query.filter_by(
        id=id, user_id=current_user.id
    ).first_or_404()

    filename = photo.filename

    db.session.delete(photo)
    db.session.commit()

    if Path(filename).name == filename:
        try:
            (UPLOAD_FOLDER / filename).unlink(missing_ok=True)
        except OSError:
            app.logger.exception("Ошибка удаления файла")

    flash("Фотография удалена.", "info")

    return redirect(url_for("photos"))


# Регистрация пользователя

@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        try:
            if not re.fullmatch(r"[\w.-]{3,30}", username):
                raise ValueError("Логин должен содержать от 3 до 30 символов без пробелов.")

            if not 6 <= len(password) <= 128:
                raise ValueError("Пароль должен содержать от 6 до 128 символов.")

            if password != confirm_password:
                raise ValueError("Пароли не совпадают.")

            if User.query.filter_by(username=username).first():
                raise ValueError("Такой логин уже существует.")

            height = check_number(
                request.form.get("height"), "Рост", 80, 250
            )

            age = check_age(request.form.get("age"))

            user = User(
                username=username,
                password=generate_password_hash(password, method="scrypt"),
                height=height,
                age=age
            )

            db.session.add(user)
            db.session.commit()

            flash("Регистрация прошла успешно!", "success")

            return redirect(url_for("login"))

        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")

        except Exception:
            db.session.rollback()
            app.logger.exception("Ошибка регистрации")
            flash("Не удалось зарегистрировать пользователя.", "danger")

    return render_template("register.html")


# Вход в аккаунт

@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        user = User.query.filter_by(username=username).first()

        if user and check_password_hash(user.password, password):
            login_user(user)
            session.pop("_csrf_token", None)

            return redirect(url_for("index"))

        flash("Неверный логин или пароль.", "danger")

    return render_template("login.html")


# Выход из аккаунта

@app.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session.pop("_csrf_token", None)

    flash("Вы вышли из аккаунта.", "info")

    return redirect(url_for("login"))


# Перенос фотографий из старой версии

def migrate_legacy_photos():
    old_folder = BASE_DIR / "static" / "uploads"

    if not old_folder.exists():
        return

    for file in old_folder.iterdir():
        if file.is_symlink() or not file.is_file():
            raise RuntimeError(f"Проверьте старую папку фотографий: {file.name}")

        target = UPLOAD_FOLDER / file.name

        if target.exists():
            if file.read_bytes() != target.read_bytes():
                raise RuntimeError(f"Совпадение имён файлов: {file.name}")

            file.unlink()
        else:
            shutil.move(str(file), str(target))

    old_folder.rmdir()


# Создание таблиц базы данных

with app.app_context():
    db.create_all()
    migrate_legacy_photos()


# Запуск приложения

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
