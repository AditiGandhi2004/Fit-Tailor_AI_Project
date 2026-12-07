import os, io, json, uuid, hmac, hashlib, secrets, base64, sqlite3
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

import requests
from cryptography.fernet import Fernet
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, abort, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

load_dotenv()
BASE = Path(__file__).resolve().parent
DATA = BASE / 'data'
UPLOADS = DATA / 'encrypted_photos'
DATA.mkdir(exist_ok=True); UPLOADS.mkdir(exist_ok=True)
DB_PATH = DATA / 'fittailor.db'

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv('FLASK_SECRET_KEY') or secrets.token_hex(32),
    MAX_CONTENT_LENGTH=9 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.getenv('COOKIE_SECURE', '0') == '1',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
limiter = Limiter(get_remote_address, app=app, default_limits=['300 per hour'], storage_uri=os.getenv('RATELIMIT_STORAGE_URI','memory://'))

@app.after_request
def security_headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
    response.headers['Cache-Control'] = 'no-store' if request.path.startswith(('/order/','/admin','/tailor','/my-orders')) else 'no-cache'
    if app.config['SESSION_COOKIE_SECURE']:
        response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
    return response

PRODUCTS = [
    {'id':'D101','name':'Classic A-Line Dress','category':'Dress','price':1899,'fabric':'Cotton blend','image':'https://images.unsplash.com/photo-1595777457583-95e059d581b8?w=800'},
    {'id':'D102','name':'Floral Summer Midi','category':'Dress','price':2299,'fabric':'Rayon','image':'https://images.unsplash.com/photo-1612336307429-8a898d10e223?w=800'},
    {'id':'D103','name':'Elegant Evening Gown','category':'Gown','price':4599,'fabric':'Georgette','image':'https://images.unsplash.com/photo-1566174053879-31528523f8ae?w=800'},
    {'id':'D104','name':'Everyday Linen Shirt Dress','category':'Dress','price':1999,'fabric':'Linen blend','image':'https://images.unsplash.com/photo-1591369822096-ffd140ec948f?w=800'},
]
STATUSES = ['Awaiting Payment','Measurement Review','Ready for Tailoring','Tailoring','Quality Check','Ready to Ship','Dispatched','Delivered','Cancelled']


def db():
    con = sqlite3.connect(DB_PATH); con.row_factory = sqlite3.Row; return con


def init_db():
    con = db()
    con.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'customer', created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at TEXT NOT NULL, product_id TEXT NOT NULL, product_name TEXT NOT NULL, price INTEGER NOT NULL, color TEXT, size_method TEXT, measurements TEXT, measurement_source TEXT, fit_preference TEXT, tailoring_notes TEXT, status TEXT NOT NULL, tailor_id INTEGER, tailor_notes TEXT, payment_status TEXT NOT NULL DEFAULT 'Pending', payment_order_id TEXT, payment_id TEXT, shipping_id TEXT, tracking_url TEXT, encrypted_photo TEXT, photo_name TEXT, FOREIGN KEY(user_id) REFERENCES users(id), FOREIGN KEY(tailor_id) REFERENCES users(id));
    CREATE TABLE IF NOT EXISTS csrf_tokens(token TEXT PRIMARY KEY, created_at TEXT NOT NULL);
    ''')
    con.commit(); con.close()
init_db()


def photo_cipher():
    key = os.getenv('PHOTO_ENCRYPTION_KEY')
    key_file = DATA / '.photo_key'
    if key:
        return Fernet(key.encode())
    if key_file.exists():
        return Fernet(key_file.read_bytes())
    generated = Fernet.generate_key(); key_file.write_bytes(generated); os.chmod(key_file, 0o600)
    return Fernet(generated)
CIPHER = photo_cipher()


def csrf_token():
    if '_csrf' not in session: session['_csrf'] = secrets.token_urlsafe(32)
    return session['_csrf']
app.jinja_env.globals['csrf_token'] = csrf_token

@app.before_request
def protect_post():
    if request.method == 'POST':
        supplied = request.form.get('_csrf') or (request.get_json(silent=True) or {}).get('_csrf')
        if not supplied or not hmac.compare_digest(str(supplied), str(session.get('_csrf', ''))):
            abort(400, 'Invalid or expired form token. Refresh the page and try again.')


def current_user():
    if not session.get('user_id'): return None
    con=db(); user=con.execute('SELECT id,name,email,role FROM users WHERE id=?',(session['user_id'],)).fetchone(); con.close()
    return user
app.jinja_env.globals['current_user'] = current_user


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not current_user(): flash('Please sign in to continue.','warning'); return redirect(url_for('login'))
        return fn(*a, **kw)
    return wrapper

def role_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            user=current_user()
            if not user: return redirect(url_for('login'))
            if user['role'] not in roles: abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco

def product(pid): return next((p for p in PRODUCTS if p['id']==pid), PRODUCTS[0])
def order_for_user(oid, user):
    con=db(); row=con.execute('SELECT o.*,u.name customer,t.name tailor_name FROM orders o JOIN users u ON u.id=o.user_id LEFT JOIN users t ON t.id=o.tailor_id WHERE o.id=?',(oid,)).fetchone(); con.close()
    if not row: abort(404)
    if user['role']=='customer' and row['user_id'] != user['id']: abort(403)
    if user['role']=='tailor' and row['tailor_id'] != user['id']: abort(403)
    return row

@app.route('/')
def index(): return render_template('index.html', products=PRODUCTS)

@app.route('/api/chat', methods=['POST'])
@limiter.limit('30 per hour')
def chat():
    data=request.get_json(silent=True) or {}; message=str(data.get('message','')).strip()[:1500]
    if not message: return jsonify(error='Enter a message.'),400
    key=os.getenv('GEMINI_API_KEY')
    if not key: return jsonify(reply='I can help with garment choices, measurements, fit preferences and tailoring notes. The Gemini API key is not configured yet; you can still place an order using the guided form.')
    try:
        from google import genai
        client=genai.Client(api_key=key)
        prompt='You are FitTailor AI, a concise fashion shopping and tailoring assistant. Ask one question at a time. Never guarantee exact fit from a photo, invent stock or delivery dates, or give medical/body-image judgements. Explain that photo-based measurements are experimental and require tailor verification. Customer message: '+message
        result=client.models.generate_content(model=os.getenv('GEMINI_MODEL','gemini-2.0-flash'),contents=prompt)
        return jsonify(reply=result.text or 'I can help with your garment and fit preferences.')
    except Exception:
        app.logger.exception('Gemini request failed'); return jsonify(reply='The AI assistant is temporarily unavailable. Please use the guided order form or try again later.')

@app.route('/register', methods=['GET','POST'])
@limiter.limit('5 per hour', methods=['POST'])
def register():
    if request.method=='POST':
        name=request.form.get('name','').strip(); email=request.form.get('email','').strip().lower(); pw=request.form.get('password','')
        if not name or len(name)>100 or '@' not in email or len(pw)<10:
            flash('Enter a valid name/email and a password of at least 10 characters.','danger')
        else:
            try:
                con=db(); cur=con.execute('INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)',(name,email,generate_password_hash(pw), 'customer',datetime.utcnow().isoformat())); con.commit(); uid=cur.lastrowid; con.close()
                session.clear(); session['user_id']=uid; session.permanent=True; flash('Account created. Welcome to FitTailor!','success'); return redirect(url_for('index'))
            except sqlite3.IntegrityError: flash('An account with that email already exists.','danger')
    return render_template('auth.html', mode='register')

@app.route('/login', methods=['GET','POST'])
@limiter.limit('10 per 15 minutes', methods=['POST'])
def login():
    if request.method=='POST':
        email=request.form.get('email','').strip().lower(); pw=request.form.get('password','')
        con=db(); user=con.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone(); con.close()
        if user and check_password_hash(user['password_hash'],pw):
            session.clear(); session['user_id']=user['id']; session.permanent=True
            flash('Signed in successfully.','success')
            return redirect(url_for('admin') if user['role']=='admin' else url_for('tailor_dashboard') if user['role']=='tailor' else url_for('index'))
        flash('Invalid email or password.','danger')
    return render_template('auth.html', mode='login')

@app.route('/logout', methods=['POST'])
@login_required
def logout(): session.clear(); flash('You have been signed out.','success'); return redirect(url_for('index'))

@app.route('/api/estimate-measurements', methods=['POST'])
@login_required
def estimate_measurements():
    """Experimental front-view silhouette estimate. Requires a full-body image and known height."""
    image=request.files.get('photo'); height=request.form.get('height_cm','')
    try: height=float(height)
    except: return jsonify(error='Enter your height in centimetres.'),400
    if not 120 <= height <= 220: return jsonify(error='Height must be between 120 and 220 cm.'),400
    if not image or image.mimetype not in ('image/jpeg','image/png','image/webp'): return jsonify(error='Upload a JPG, PNG or WebP image.'),400
    raw=image.read()
    if len(raw)>8*1024*1024: return jsonify(error='Image must be smaller than 8 MB.'),400
    try:
        import cv2, numpy as np
        arr=np.frombuffer(raw,dtype=np.uint8); frame=cv2.imdecode(arr,cv2.IMREAD_COLOR)
        if frame is None: raise ValueError('Image could not be decoded')
        h,w=frame.shape[:2]
        if h<300 or w<150: return jsonify(error='Use a clearer, full-body portrait photo.'),400
        # GrabCut foreground extraction: best results with a plain, contrasting background.
        mask=np.zeros((h,w),np.uint8); bg=np.zeros((1,65),np.float64); fg=np.zeros((1,65),np.float64)
        rect=(int(w*.12),int(h*.03),int(w*.76),int(h*.94))
        cv2.grabCut(frame,mask,rect,bg,fg,5,cv2.GC_INIT_WITH_RECT)
        binary=np.where((mask==cv2.GC_FGD)|(mask==cv2.GC_PR_FGD),255,0).astype('uint8')
        contours,_=cv2.findContours(binary,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        if not contours: return jsonify(error='Could not detect a person. Try a full-body photo against a plain background.'),422
        cnt=max(contours,key=cv2.contourArea); x,y,bw,bh=cv2.boundingRect(cnt)
        if bh < h*.48 or bw < w*.12: return jsonify(error='Person detection was uncertain. Use a full-body, front-facing photo.'),422
        # Pixel-to-cm calibration using the supplied height. Width bands are intentionally approximate.
        scale=height/bh
        def band_width(frac, band=0.025):
            yy=y+int(bh*frac); y1=max(y,yy-int(bh*band)); y2=min(y+bh,yy+int(bh*band))
            pts=np.where(binary[y1:y2,:]>0)
            if len(pts[1])<8: return None
            return float((pts[1].max()-pts[1].min()+1)*scale)
        bust_w=band_width(.34); waist_w=band_width(.49); hip_w=band_width(.62)
        if not all(v and v>8 for v in (bust_w,waist_w,hip_w)):
            return jsonify(error='Could not confidently identify body regions. Please enter measurements manually.'),422
        # Front-view width-to-circumference conversion is a rough population-level approximation.
        values={'bust':round(bust_w*1.72,1),'waist':round(waist_w*1.72,1),'hips':round(hip_w*1.72,1)}
        # Encrypt original photo before persistent storage; raw image is not written to disk.
        token=uuid.uuid4().hex+'.enc'; (UPLOADS/token).write_bytes(CIPHER.encrypt(raw)); os.chmod(UPLOADS/token,0o600)
        return jsonify(measurements=values,photo_token=token,confidence='low-to-moderate',notice='Experimental estimate from one front-view photo. Perspective, clothing, pose and body shape can cause substantial error. Confirm each measurement with a tape measure or tailor before production.')
    except ImportError:
        return jsonify(error='Photo estimation dependencies are missing. Run: pip install opencv-python-headless numpy'),503
    except Exception:
        app.logger.exception('Measurement estimation failed')
        return jsonify(error='Photo analysis failed. Please use manual measurements or try another photo.'),422

@app.route('/orders/create', methods=['POST'])
@login_required
def create_order():
    user=current_user(); p=product(request.form.get('product_id'))
    method=request.form.get('size_method','manual'); measurements={}
    for key in ('height','bust','waist','hips','shoulder','sleeve','dress_length'):
        val=request.form.get(key,'').strip()
        if val:
            try:
                n=float(val)
                if not 20 <= n <= 250: raise ValueError()
                measurements[key]=n
            except: flash(f'Invalid measurement: {key}. Use centimetres.','danger'); return redirect(url_for('index'))
    if method=='manual' and not all(k in measurements for k in ('bust','waist','hips')):
        flash('Please enter bust, waist and hip measurements, or choose photo estimate.','warning'); return redirect(url_for('index'))
    if method=='photo' and not request.form.get('photo_token'):
        flash('Complete the photo estimate first.','warning'); return redirect(url_for('index'))
    token=request.form.get('photo_token') or None
    if token and (not token.endswith('.enc') or not (UPLOADS/token).exists()): abort(400)
    rec='Tailor review required'
    if method=='manual':
        largest=max(measurements['bust'],measurements['waist'],measurements['hips'])
        rec='XS' if largest<82 else 'S' if largest<90 else 'M' if largest<98 else 'L' if largest<106 else 'XL'
    oid='FT-'+uuid.uuid4().hex[:8].upper()
    con=db(); con.execute('''INSERT INTO orders(id,user_id,created_at,product_id,product_name,price,color,size_method,measurements,measurement_source,fit_preference,tailoring_notes,status,encrypted_photo,photo_name) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',(oid,user['id'],datetime.utcnow().isoformat(timespec='seconds'),p['id'],p['name'],p['price'],request.form.get('color','As shown')[:60],method,json.dumps(measurements), 'Photo estimate' if method=='photo' else 'Manual entry',request.form.get('fit_preference','Regular')[:40],request.form.get('tailoring_notes','')[:1000],'Measurement Review',token,secure_filename(request.form.get('photo_name','body-photo')) if token else None)); con.commit(); con.close()
    return redirect(url_for('order_detail',oid=oid))

@app.route('/order/<oid>')
@login_required
def order_detail(oid):
    row=order_for_user(oid,current_user()); return render_template('order.html',order=row,statuses=STATUSES)

@app.route('/my-orders')
@login_required
def my_orders():
    u=current_user(); con=db(); rows=con.execute('SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC',(u['id'],)).fetchall(); con.close(); return render_template('orders.html',orders=rows)

@app.route('/secure-photo/<oid>')
@login_required
def secure_photo(oid):
    row=order_for_user(oid,current_user())
    if not row['encrypted_photo']: abort(404)
    token=row['encrypted_photo']
    if not token.endswith('.enc') or Path(token).name != token: abort(404)
    path=UPLOADS/token
    if not path.exists(): abort(404)
    try: plain=CIPHER.decrypt(path.read_bytes())
    except Exception: abort(404)
    response=send_file(io.BytesIO(plain),mimetype='application/octet-stream',download_name=row['photo_name'] or 'customer-photo',as_attachment=True,max_age=0)
    response.headers['Cache-Control']='no-store, private'
    return response

@app.route('/api/payment/create', methods=['POST'])
@login_required
def payment_create():
    data=request.get_json(silent=True) or {}; oid=data.get('order_id',''); order=order_for_user(oid,current_user())
    key=os.getenv('RAZORPAY_KEY_ID'); secret=os.getenv('RAZORPAY_KEY_SECRET')
    if not key or not secret: return jsonify(error='Razorpay is not configured. Add test keys to .env.'),503
    try:
        import razorpay
        client=razorpay.Client(auth=(key,secret))
        rp=client.order.create({'amount':int(order['price'])*100,'currency':'INR','receipt':oid,'notes':{'fit_tailor_order':oid}})
        con=db(); con.execute('UPDATE orders SET payment_order_id=? WHERE id=?',(rp['id'],oid)); con.commit(); con.close()
        return jsonify(key_id=key,razorpay_order_id=rp['id'],amount=rp['amount'],currency='INR',name='FitTailor AI',description=order['product_name'],customer_name=current_user()['name'],customer_email=current_user()['email'])
    except Exception:
        app.logger.exception('Razorpay order creation failed'); return jsonify(error='Could not create payment order. Check Razorpay test credentials.'),502

@app.route('/api/payment/verify', methods=['POST'])
@login_required
def payment_verify():
    data=request.get_json(silent=True) or {}; oid=data.get('order_id',''); order=order_for_user(oid,current_user())
    secret=os.getenv('RAZORPAY_KEY_SECRET',''); rp_order=data.get('razorpay_order_id',''); rp_payment=data.get('razorpay_payment_id',''); signature=data.get('razorpay_signature','')
    expected=hmac.new(secret.encode(),f'{rp_order}|{rp_payment}'.encode(),hashlib.sha256).hexdigest() if secret else ''
    if not secret or not hmac.compare_digest(expected,signature) or rp_order != order['payment_order_id']:
        return jsonify(error='Payment signature verification failed.'),400
    con=db(); con.execute("UPDATE orders SET payment_status='Paid',payment_id=?,status='Measurement Review' WHERE id=?",(rp_payment,oid)); con.commit(); con.close()
    return jsonify(ok=True,message='Payment verified securely.')

@app.route('/admin')
@role_required('admin')
def admin():
    con=db(); orders=con.execute('SELECT o.*,u.name customer,t.name tailor_name FROM orders o JOIN users u ON u.id=o.user_id LEFT JOIN users t ON t.id=o.tailor_id ORDER BY o.created_at DESC').fetchall(); tailors=con.execute("SELECT id,name,email FROM users WHERE role='tailor' ORDER BY name").fetchall(); con.close()
    return render_template('admin.html',orders=orders,tailors=tailors,statuses=STATUSES)

@app.route('/admin/tailors/create', methods=['POST'])
@role_required('admin')
def create_tailor():
    name=request.form.get('name','').strip(); email=request.form.get('email','').strip().lower(); pw=request.form.get('password','')
    if not name or '@' not in email or len(pw)<12: flash('Enter a valid name/email and temporary password (12+ characters).','danger')
    else:
        try:
            con=db(); con.execute('INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)',(name,email,generate_password_hash(pw),'tailor',datetime.utcnow().isoformat())); con.commit(); con.close(); flash('Tailor account created. Share credentials securely.','success')
        except sqlite3.IntegrityError: flash('That email is already registered.','danger')
    return redirect(url_for('admin'))

@app.route('/admin/order/update', methods=['POST'])
@role_required('admin')
def admin_update_order():
    oid=request.form.get('order_id'); status=request.form.get('status'); tailor=request.form.get('tailor_id') or None; notes=request.form.get('tailor_notes','')[:1000]
    if status not in STATUSES: abort(400)
    con=db(); con.execute('UPDATE orders SET status=?,tailor_id=?,tailor_notes=? WHERE id=?',(status,tailor,notes,oid)); con.commit(); con.close(); flash('Order workflow updated.','success'); return redirect(url_for('admin'))

@app.route('/tailor')
@role_required('tailor')
def tailor_dashboard():
    u=current_user(); con=db(); orders=con.execute('SELECT o.*,u.name customer FROM orders o JOIN users u ON u.id=o.user_id WHERE o.tailor_id=? ORDER BY o.created_at DESC',(u['id'],)).fetchall(); con.close(); return render_template('tailor.html',orders=orders,statuses=STATUSES)

@app.route('/tailor/order/update', methods=['POST'])
@role_required('tailor')
def tailor_update():
    oid=request.form.get('order_id'); status=request.form.get('status'); notes=request.form.get('tailor_notes','')[:1000]
    if status not in ('Ready for Tailoring','Tailoring','Quality Check','Ready to Ship'): abort(400)
    u=current_user(); con=db(); cur=con.execute('UPDATE orders SET status=?,tailor_notes=? WHERE id=? AND tailor_id=?',(status,notes,oid,u['id'])); con.commit(); con.close()
    if cur.rowcount==0: abort(404)
    flash('Order progress saved.','success'); return redirect(url_for('tailor_dashboard'))

@app.route('/admin/shipping/create', methods=['POST'])
@role_required('admin')
def create_shipping():
    oid=request.form.get('order_id'); order=order_for_user(oid,current_user()); email=os.getenv('SHIPROCKET_EMAIL'); password=os.getenv('SHIPROCKET_PASSWORD')
    if not email or not password: flash('Shiprocket is not configured. Add credentials to .env.','warning'); return redirect(url_for('admin'))
    # Uses configured customer and order information; address fields are collected from admin at dispatch.
    addr={k:request.form.get(k,'').strip() for k in ('shipping_name','shipping_phone','shipping_address','shipping_city','shipping_state','shipping_pincode')}
    if not all(addr.values()): flash('Complete all shipping address fields before creating a shipment.','danger'); return redirect(url_for('admin'))
    try:
        base=os.getenv('SHIPROCKET_BASE_URL','https://apiv2.shiprocket.in/v1/external')
        token_res=requests.post(base+'/auth/login',json={'email':email,'password':password},timeout=20); token_res.raise_for_status(); token=token_res.json()['token']
        payload={'order_id':oid,'order_date':order['created_at'][:10],'pickup_location':os.getenv('SHIPROCKET_PICKUP_LOCATION','Primary'),'billing_customer_name':addr['shipping_name'],'billing_last_name':'','billing_address':addr['shipping_address'],'billing_city':addr['shipping_city'],'billing_pincode':addr['shipping_pincode'],'billing_state':addr['shipping_state'],'billing_country':'India','billing_email':current_user()['email'],'billing_phone':addr['shipping_phone'],'shipping_is_billing':True,'order_items':[{'name':order['product_name'],'sku':order['product_id'],'units':1,'selling_price':order['price']}],'payment_method':'Prepaid' if order['payment_status']=='Paid' else 'COD','sub_total':order['price'],'length':30,'breadth':20,'height':5,'weight':0.6}
        r=requests.post(base+'/orders/create/adhoc',json=payload,headers={'Authorization':'Bearer '+token},timeout=25); r.raise_for_status(); result=r.json(); shipid=str(result.get('shipment_id') or result.get('order_id') or '')
        con=db(); con.execute("UPDATE orders SET shipping_id=?,status='Dispatched' WHERE id=?",(shipid,oid)); con.commit(); con.close(); flash('Shipment created with Shiprocket. Shipment ID: '+shipid,'success')
    except Exception:
        app.logger.exception('Shiprocket shipment creation failed'); flash('Shiprocket request failed. Check credentials, pickup location and address details.','danger')
    return redirect(url_for('admin'))

@app.errorhandler(403)
def forbidden(e): return render_template('error.html',code=403,message='You do not have permission to access this page.'),403
@app.errorhandler(404)
def not_found(e): return render_template('error.html',code=404,message='The requested page or order was not found.'),404

@app.cli.command('create-admin')
def create_admin():
    """Create an administrator: flask --app app create-admin"""
    import getpass
    name=input('Admin name: ').strip(); email=input('Admin email: ').strip().lower(); pw=getpass.getpass('Password (12+ chars): ')
    if len(pw)<12: print('Password must be at least 12 characters.'); return
    try:
        con=db(); con.execute('INSERT INTO users(name,email,password_hash,role,created_at) VALUES(?,?,?,?,?)',(name,email,generate_password_hash(pw),'admin',datetime.utcnow().isoformat())); con.commit(); con.close(); print('Admin account created.')
    except sqlite3.IntegrityError: print('That email already exists.')

if __name__=='__main__':
    app.run(host='127.0.0.1',port=int(os.getenv('PORT','5000')),debug=os.getenv('FLASK_DEBUG','0')=='1')
